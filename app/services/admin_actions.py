from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import (
    KIND_REJECTED,
    PERIOD_STATUS_CLOSED,
    PERIOD_STATUS_OPEN,
    STATE_IDLE,
    STATUS_CONFIRMED,
    STATUS_EXEMPT,
    STATUS_PENDING,
    STATUS_REJECTED,
    SUB_ARCHIVED,
    SUB_CANCELLED,
    SUB_CONFIRMED,
    SUB_DRAFT,
    SUB_REJECTED,
    utcnow,
)
from ..models import (
    AdminUser,
    AuditLog,
    DialogState,
    ImportIssue,
    Meter,
    Owner,
    Payment,
    Period,
    StoredFile,
    Submission,
)
from ..security import hash_password, verify_password
from . import billing
from . import calc
from . import payments as payments_service
from .invites import new_invite_token, reset_invite
from .max_client import MaxClient, cb_button
from .notifications import send_dm
from .periods import (
    add_payments_for_owner,
    ensure_periods,
    parse_month_key,
    period_label,
)
from .settings_service import (
    DEFAULT_TEMPLATES,
    EDITABLE_SETTING_KEYS,
    get_setting,
    set_setting,
)
from .templates import render_template


def audit(db: Session, actor: str, action: str, entity_type: str = "", entity_id: str | int = "", details: str = "") -> None:
    db.add(
        AuditLog(
            actor=actor or "admin",
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            details=details[:2000],
        )
    )


def parse_amount(raw: str | None) -> tuple[bool, Decimal | None]:
    text = (raw or "").strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    text = text.replace("₽", "").replace("руб.", "").replace("руб", "")
    if not text:
        return True, None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return False, None
    if value < 0 or value > Decimal("99999999.99"):
        return False, None
    if value.as_tuple().exponent < -2:
        return False, None
    return True, value.quantize(Decimal("0.01"))


def parse_signed_amount(raw: str | None) -> tuple[bool, Decimal | None]:
    text = (raw or "").strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    text = text.replace("₽", "").replace("руб.", "").replace("руб", "")
    if not text:
        return True, None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return False, None
    if value < Decimal("-99999999.99") or value > Decimal("99999999.99"):
        return False, None
    if value.as_tuple().exponent < -2:
        return False, None
    return True, value.quantize(Decimal("0.01"))


def _cancel_drafts(db: Session, payment_ids: list[int]) -> None:
    if not payment_ids:
        return
    drafts = db.scalars(
        select(Submission).where(Submission.payment_id.in_(payment_ids), Submission.status == SUB_DRAFT)
    ).all()
    for draft in drafts:
        draft.status = SUB_CANCELLED
        draft.is_current = False
    states = db.scalars(select(DialogState).where(DialogState.payment_id.in_(payment_ids))).all()
    for state in states:
        state.state = STATE_IDLE
        state.payment_id = None
        state.submission_id = None
        state.context = ""


def _set_owner_amount(db: Session, payment: Payment, amount: Decimal | None) -> None:
    if amount is None:
        return
    current = billing.current_full_submission(payment)
    if current is not None:
        current.amount_declared = amount
        payment.manual_amount = None
    else:
        payment.manual_amount = amount


def apply_payment_action(
    db: Session,
    payment_id: int,
    action: str,
    amount_raw: str | None,
    comment_raw: str | None,
    settings: Settings,
    max_client: MaxClient | None,
    actor: str = "admin",
) -> tuple[bool, str]:
    payment = payments_service.get_payment_full(db, payment_id)
    if payment is None:
        return False, "Платёж не найден."
    ok, amount = parse_amount(amount_raw)
    if not ok:
        return False, "Некорректная сумма. Укажите число, например 1250 или 1250,50."
    comment = (comment_raw or "").strip()
    if len(comment) > 2000:
        return False, "Комментарий слишком длинный (максимум 2000 символов)."

    old_status = payment.status
    owner = payment.owner
    period = payment.period
    now = utcnow()

    if action == "save":
        payment.admin_comment = comment
        _set_owner_amount(db, payment, amount)
        billing.recalc_payment(db, payment.id, recalc_subsequent=True)
        audit(db, actor, "payment_saved", "payment", payment.id, f"amount={amount}, comment_len={len(comment)}")
        db.commit()
        return True, "Сумма и комментарий сохранены."

    if action == "confirm":
        _set_owner_amount(db, payment, amount)
        payment.manual_status = STATUS_CONFIRMED
        payment.admin_comment = comment
        payment.confirmed_at = now
        _cancel_drafts(db, [payment.id])
        current = billing.current_full_submission(payment)
        if current is not None:
            current.status = SUB_CONFIRMED
            current.reviewed_at = now
            current.review_comment = comment
            current.requires_review = False
        elif amount is None and payment.paid_total is None:
            # Ручное подтверждение без версии и суммы — оставляем как есть, только статус.
            pass
        billing.recalc_payment(db, payment.id, recalc_subsequent=True)
        audit(db, actor, "payment_confirmed", "payment", payment.id, f"{old_status} -> confirmed; amount={amount}")
        db.commit()
        return True, "Оплата подтверждена. Напоминания остановлены."

    if action == "reject":
        if not comment:
            return False, "Для отклонения укажите комментарий с причиной — он уйдёт собственнику."
        _cancel_drafts(db, [payment.id])
        latest = billing.current_full_submission(payment) or _latest_reviewable_submission(payment)
        if latest is not None:
            latest.status = SUB_REJECTED
            latest.is_current = False
            latest.reviewed_at = now
            latest.review_comment = comment
            latest.requires_review = False
        payment.manual_status = STATUS_REJECTED
        payment.admin_comment = comment
        payment.confirmed_at = None
        billing.recalc_payment(db, payment.id, recalc_subsequent=True)
        audit(db, actor, "payment_rejected", "payment", payment.id, f"{old_status} -> rejected; comment={comment[:300]}")

        text = render_template(
            get_setting(db, "tpl_rejected"),
            {
                "name": owner.full_name,
                "period_label": period_label(period),
                "title": period.title,
                "payment_for": period.payment_for,
                "due_date": period.due_date.strftime("%d.%m.%Y"),
                "comment": comment,
            },
        ).strip()
        buttons = [
            [cb_button("Сдать заново", "menu:pay")],
            [cb_button("Данные о платежах", "menu:admin_payments" if owner.is_admin else "menu:my_payments"), cb_button("В меню", "menu:main")],
        ]
        log = send_dm(
            db,
            max_client,
            owner,
            text,
            KIND_REJECTED,
            buttons=buttons,
            payment=payment,
            period=period,
        )
        db.commit()
        if log.status == "sent":
            return True, "Оплата отклонена, собственнику отправлено уведомление в MAX."
        return True, f"Оплата отклонена. Уведомление в MAX не отправлено: {log.error}"

    if action == "exempt":
        if amount is not None:
            payment.manual_amount = amount
        payment.manual_status = STATUS_EXEMPT
        payment.admin_comment = comment
        payment.confirmed_at = None
        _cancel_drafts(db, [payment.id])
        billing.recalc_payment(db, payment.id, recalc_subsequent=True)
        audit(db, actor, "payment_exempt", "payment", payment.id, f"{old_status} -> exempt")
        db.commit()
        return True, "Собственник освобождён от оплаты за этот период. Напоминания остановлены."

    if action == "reset":
        payment.manual_amount = None
        payment.manual_status = None
        payment.admin_comment = ""
        payment.confirmed_at = None
        for sub in payment.submissions:
            if sub.status not in (SUB_DRAFT, SUB_CANCELLED):
                sub.status = SUB_ARCHIVED
                sub.is_current = False
        _cancel_drafts(db, [payment.id])
        billing.recalc_payment(db, payment.id, recalc_subsequent=True)
        audit(db, actor, "payment_reset", "payment", payment.id, f"{old_status} -> pending")
        db.commit()
        return True, "Статус сброшен в «Не сдал». Напоминания возобновятся по графику."

    return False, "Неизвестное действие."


def fix_payment_readings(
    db: Session,
    payment_id: int,
    readings_raw: dict[str, str],
    actor: str = "admin",
) -> tuple[bool, str]:
    payment = payments_service.get_payment_full(db, payment_id)
    if payment is None:
        return False, "Платёж не найден."
    parsed: dict[int, Decimal | None] = {}
    for key, raw in readings_raw.items():
        if not str(key).startswith("current_"):
            continue
        try:
            meter_id = int(str(key).split("_", 1)[1])
        except ValueError:
            continue
        text = (raw or "").strip()
        if not text:
            continue
        value = calc.parse_reading(text)
        if value is None:
            return False, "Некорректное показание. Укажите неотрицательное число, например 6304 или 6304,5."
        parsed[meter_id] = value
    ok, message = billing.apply_manual_readings(db, payment, parsed, actor=actor)
    if not ok:
        return False, message
    audit(db, actor, "payment_readings_fixed", "payment", payment.id, f"readings={ {k: str(v) for k, v in parsed.items()} }")
    db.commit()
    return True, message + " После проверки подтвердите оплату или отклоните данные."


def _latest_reviewable_submission(payment: Payment) -> Submission | None:
    candidates = [s for s in payment.submissions if s.status not in (SUB_CANCELLED, SUB_DRAFT)]
    if not candidates:
        return None
    return max(candidates, key=lambda s: s.attempt_no)


# ---------------------------------------------------------------------------
# Собственники
# ---------------------------------------------------------------------------

def create_owner(
    db: Session,
    *,
    full_name: str,
    unit: str,
    share: str,
    is_payer: bool,
    is_admin: bool,
    notes: str = "",
    actor: str = "admin",
) -> tuple[bool, str, Owner | None]:
    full_name = (full_name or "").strip()
    if not full_name:
        return False, "Укажите ФИО или название.", None
    if len(full_name) > 200:
        return False, "Слишком длинное имя.", None
    owner = Owner(
        full_name=full_name,
        unit=(unit or "").strip()[:120],
        share=(share or "").strip()[:60],
        is_payer=is_payer,
        is_admin=is_admin,
        notes=(notes or "").strip()[:1000],
        invite_token=new_invite_token(),
    )
    db.add(owner)
    db.flush()
    if is_payer:
        add_payments_for_owner(db, owner)
    audit(db, actor, "owner_created", "owner", owner.id, f"{full_name}; payer={is_payer}; admin={is_admin}")
    db.commit()
    return True, f"Собственник «{full_name}» добавлен.", owner


def update_owner(
    db: Session,
    owner_id: int,
    *,
    full_name: str,
    unit: str,
    share: str,
    is_payer: bool,
    is_admin: bool,
    notes: str = "",
    phone: str = "",
    opening_balance: str | None = None,
    opening_balance_note: str | None = None,
    actor: str = "admin",
) -> tuple[bool, str]:
    owner = db.get(Owner, owner_id)
    if owner is None:
        return False, "Собственник не найден."
    full_name = (full_name or "").strip()
    if not full_name:
        return False, "Укажите ФИО или название."
    if len(full_name) > 200:
        return False, "Слишком длинное имя."
    if len(phone or "") > 60:
        return False, "Слишком длинный телефон."
    balance_value: Decimal | None = None
    if opening_balance is not None:
        ok, balance_value = parse_signed_amount(opening_balance)
        if not ok:
            return False, "Некорректный справочный баланс на 01.01.2027. Укажите число, например -500 или 1200,50 (минус — долг, плюс — переплата)."
    if opening_balance_note is not None and len(opening_balance_note) > 1000:
        return False, "Слишком длинная заметка к балансу (максимум 1000 символов)."
    was_payer = owner.is_payer
    owner.full_name = full_name
    owner.unit = (unit or "").strip()[:120]
    owner.share = (share or "").strip()[:60]
    owner.phone = (phone or "").strip()[:60]
    owner.is_payer = is_payer
    owner.is_admin = is_admin
    owner.notes = (notes or "").strip()[:1000]
    if opening_balance is not None:
        owner.opening_balance = balance_value if balance_value is not None else Decimal("0.00")
        owner.opening_balance_manual = True
        for issue in db.scalars(
            select(ImportIssue).where(
                ImportIssue.owner_id == owner.id,
                ImportIssue.issue_type == "opening_balance",
                ImportIssue.status == "open",
            )
        ).all():
            issue.status = "resolved"
            issue.resolution = "Баланс проверен администратором в карточке собственника"
            issue.resolved_by = actor
            issue.resolved_at = utcnow()
    if opening_balance_note is not None:
        owner.opening_balance_note = opening_balance_note.strip()[:1000]
    db.flush()
    if is_payer and not was_payer:
        add_payments_for_owner(db, owner)
    if opening_balance is not None:
        billing.recalc_all_payments(db, owner_id=owner.id)
    audit(db, actor, "owner_updated", "owner", owner.id, f"{full_name}; payer={is_payer}; admin={is_admin}")
    db.commit()
    return True, "Данные собственника сохранены."


def update_meter(
    db: Session,
    owner_id: int,
    meter_id: int,
    *,
    name: str,
    base_reading_raw: str | None,
    base_consumption_raw: str | None = None,
    is_active: bool = True,
    actor: str = "admin",
) -> tuple[bool, str]:
    meter = db.get(Meter, meter_id)
    if meter is None or meter.owner_id != owner_id:
        return False, "Счётчик не найден."
    clean_name = (name or "").strip()
    if not clean_name:
        return False, "Укажите название/номер помещения счётчика."
    if len(clean_name) > 120:
        return False, "Слишком длинное название счётчика."
    conflict = db.scalar(
        select(Meter).where(
            Meter.owner_id == owner_id,
            Meter.name == clean_name,
            Meter.id != meter.id,
        )
    )
    if conflict is not None:
        return False, "Счётчик с таким названием уже есть у этого собственника."
    base_value: Decimal | None = None
    if base_reading_raw not in (None, ""):
        base_value = calc.parse_reading(base_reading_raw)
        if base_value is None:
            return False, "Некорректное базовое показание. Укажите неотрицательное число, например 6228."
    old_name = meter.name
    meter.name = clean_name
    meter.base_reading = base_value
    if base_consumption_raw is not None:
        if (base_consumption_raw or "").strip() == "":
            meter.base_consumption = None
        else:
            consumption = calc.parse_reading(base_consumption_raw)
            if consumption is None:
                return False, "Некорректный обычный расход. Укажите неотрицательное число кВт·ч."
            meter.base_consumption = consumption
    meter.is_active = is_active
    meter.base_note = (
        f"Базовое показание изменено администратором ({utcnow().strftime('%d.%m.%Y')})"
        if base_reading_raw not in (None, "")
        else meter.base_note
    )
    if base_value is not None:
        for issue in db.scalars(
            select(ImportIssue).where(
                ImportIssue.owner_id == owner_id,
                ImportIssue.issue_type == "base_reading",
                ImportIssue.status == "open",
                ImportIssue.premise.in_([old_name, clean_name]),
            )
        ).all():
            issue.status = "resolved"
            issue.resolution = f"Базовое показание задано администратором: {base_value}"
            issue.resolved_by = actor
            issue.resolved_at = utcnow()
    db.flush()
    billing.recalc_all_payments(db, owner_id=owner_id)
    audit(
        db,
        actor,
        "meter_updated",
        "meter",
        meter.id,
        f"owner={owner_id}; name={meter.name}; base={meter.base_reading}; active={meter.is_active}",
    )
    db.commit()
    return True, "Счётчик сохранён, базовое показание и расчёты обновлены."


def save_period_tariff(
    db: Session,
    period_id: int,
    tariff_raw: str,
    mop_raw: str,
    actor: str = "admin",
) -> tuple[bool, str]:
    period = db.get(Period, period_id)
    if period is None:
        return False, "Период не найден."
    tariff_text = (tariff_raw or "").strip().replace(",", ".").replace("\u00a0", "").replace(" ", "")
    mop_text = (mop_raw or "").strip().replace(",", ".").replace("\u00a0", "").replace(" ", "")
    try:
        tariff = Decimal(tariff_text)
        mop = Decimal(mop_text)
    except InvalidOperation:
        return False, "Укажите тариф и МОП числами, например 15,95 и 400."
    if tariff < 0 or tariff > Decimal("1000") or tariff.as_tuple().exponent < -4:
        return False, "Тариф должен быть неотрицательным числом (до 4 знаков после запятой, не более 1000)."
    if mop < 0 or mop > Decimal("100000") or mop.as_tuple().exponent < -2:
        return False, "МОП должен быть неотрицательным числом (до 2 знаков, не более 100000)."
    old = (period.tariff, period.mop)
    period.tariff = calc.q4(tariff)
    period.mop = calc.q2(mop)
    db.flush()
    count = billing.recalc_all_payments(db, from_period_code=period.code)
    audit(
        db,
        actor,
        "period_tariff_updated",
        "period",
        period.id,
        f"{old[0]} -> {period.tariff}; {old[1]} -> {period.mop}; recalculated={count}",
    )
    db.commit()
    return True, f"Тариф {period.tariff} ₽/кВт·ч и МОП {calc.format_money_ru(period.mop)} сохранены. Пересчитано платежей: {count}."


def reset_owner_binding(db: Session, owner_id: int, actor: str = "admin") -> tuple[bool, str]:
    owner = db.get(Owner, owner_id)
    if owner is None:
        return False, "Собственник не найден."
    reset_invite(db, owner)
    audit(db, actor, "owner_invite_reset", "owner", owner.id, "Привязка сброшена, ссылка перевыпущена")
    db.commit()
    return True, "Привязка сброшена. Собственнику нужно отправить новую персональную ссылку."


def owner_has_history(db: Session, owner_id: int) -> bool:
    """Есть ли у собственника история, препятствующая удалению карточки."""
    files_count = db.scalar(select(func.count(StoredFile.id)).where(StoredFile.owner_id == owner_id)) or 0
    if files_count:
        return True
    non_pending = (
        db.scalar(
            select(func.count(Payment.id)).where(Payment.owner_id == owner_id, Payment.status != STATUS_PENDING)
        )
        or 0
    )
    if non_pending:
        return True
    submissions = (
        db.scalar(
            select(func.count(Submission.id))
            .join(Submission.payment)
            .where(Payment.owner_id == owner_id)
        )
        or 0
    )
    return submissions > 0


def delete_owner(db: Session, owner_id: int, actor: str = "admin") -> tuple[bool, str]:
    owner = db.get(Owner, owner_id)
    if owner is None:
        return False, "Собственник не найден."
    if owner_has_history(db, owner_id):
        return False, "Нельзя удалить собственника с историей платежей. Можно снять галочку «Участвует в платежах»."
    name = owner.full_name
    # У только что добавленного собственника могут быть только пустые строки «не сдал» — их удаляем вместе с карточкой.
    for payment in db.scalars(select(Payment).where(Payment.owner_id == owner_id)).all():
        db.delete(payment)
    state = db.get(DialogState, owner_id)
    if state is not None:
        db.delete(state)
    db.flush()
    owner = db.get(Owner, owner_id)
    if owner is not None:
        db.delete(owner)
    audit(db, actor, "owner_deleted", "owner", owner_id, name)
    db.commit()
    return True, f"Собственник «{name}» удалён."


# ---------------------------------------------------------------------------
# Периоды
# ---------------------------------------------------------------------------

def set_period_status(db: Session, period_id: int, status: str, actor: str = "admin") -> tuple[bool, str]:
    if status not in (PERIOD_STATUS_OPEN, PERIOD_STATUS_CLOSED):
        return False, "Неизвестный статус периода."
    period = db.get(Period, period_id)
    if period is None:
        return False, "Период не найден."
    if period.status == status:
        return True, "Статус периода не изменился."
    period.status = status
    if status == PERIOD_STATUS_CLOSED:
        payment_ids = list(db.scalars(select(Payment.id).where(Payment.period_id == period.id)).all())
        _cancel_drafts(db, payment_ids)
        audit(db, actor, "period_closed", "period", period.id, period.code)
        db.commit()
        return True, f"Период {period.title} закрыт. Напоминания и приём данных по нему остановлены."
    audit(db, actor, "period_opened", "period", period.id, period.code)
    db.commit()
    return True, f"Период {period.title} открыт."


def create_period_by_code(db: Session, code: str, actor: str = "admin") -> tuple[bool, str, Period | None]:
    try:
        year, month = parse_month_key(code)
    except ValueError:
        return False, "Код периода должен быть в формате ГГГГ-ММ, например 2027-03.", None
    from .periods import create_period as _create_period

    existing = db.scalar(select(Period).where(Period.code == f"{year:04d}-{month:02d}"))
    if existing is not None:
        return False, "Такой период уже существует.", existing
    period = _create_period(db, year, month)
    audit(db, actor, "period_created", "period", period.id, period.code)
    db.commit()
    return True, f"Период {period.title} создан.", period


# ---------------------------------------------------------------------------
# Настройки и пароль
# ---------------------------------------------------------------------------

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def save_settings(db: Session, form: dict[str, str], actor: str = "admin") -> tuple[bool, str]:
    errors: list[str] = []
    values: dict[str, str] = {}

    tz = (form.get("timezone") or "").strip()
    try:
        ZoneInfo(tz)
        values["timezone"] = tz
    except (ZoneInfoNotFoundError, ValueError):
        errors.append("Некорректный часовой пояс.")

    time_raw = (form.get("reminder_time") or "").strip()
    m = _TIME_RE.match(time_raw)
    if not m:
        errors.append("Время рассылки укажите в формате ЧЧ:ММ, например 10:00.")
    else:
        values["reminder_time"] = f"{int(m.group(1)):02d}:{m.group(2)}"

    days_raw = (form.get("general_days") or "").replace(";", ",").replace(" ", ",")
    days: list[int] = []
    for part in days_raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            d = int(part)
        except ValueError:
            errors.append("Дни общих напоминаний должны быть числами от 1 до 28 через запятую.")
            break
        if not 1 <= d <= 28:
            errors.append("Дни общих напоминаний должны быть от 1 до 28.")
            break
        if d not in days:
            days.append(d)
    else:
        if not days:
            errors.append("Укажите хотя бы один день общих напоминаний (например, 5,10).")
        else:
            values["general_days"] = ",".join(str(d) for d in sorted(days))

    for key, label, min_v, max_v in (
        ("debt_interval_days", "Интервал напоминаний о долге", 1, 30),
        ("due_day", "День срока оплаты", 1, 28),
        ("open_day", "День открытия периода", 1, 28),
    ):
        raw = (form.get(key) or "").strip()
        try:
            num = int(raw)
            if not min_v <= num <= max_v:
                raise ValueError
            values[key] = str(num)
        except ValueError:
            errors.append(f"{label}: целое число от {min_v} до {max_v}.")

    first_period = (form.get("first_period") or "").strip()
    if not _KEY_RE.match(first_period):
        errors.append("Первый период укажите в формате ГГГГ-ММ, например 2027-01.")
    else:
        values["first_period"] = first_period

    values["general_to_all"] = "1" if form.get("general_to_all") in ("1", "on", "true") else "0"
    values["reminder_show_progress"] = "1" if form.get("reminder_show_progress") in ("1", "on", "true") else "0"
    contact = (form.get("admin_contact") or "").strip()
    if len(contact) > 300:
        errors.append("Контакт администратора слишком длинный (максимум 300 символов).")
    else:
        values["admin_contact"] = contact

    for key, label, min_v, max_v, places in (
        ("default_tariff", "Тариф по умолчанию", Decimal("0"), Decimal("1000"), 4),
        ("default_mop", "МОП по умолчанию", Decimal("0"), Decimal("100000"), 2),
        ("jump_ratio", "Коэффициент резкого расхождения", Decimal("1"), Decimal("100"), 2),
        ("jump_min_kwh", "Минимальный скачок расхода, кВт·ч", Decimal("0"), Decimal("100000"), 2),
    ):
        raw = (form.get(key) or "").strip().replace(",", ".").replace("\u00a0", "").replace(" ", "")
        if not raw:
            # Старые формы без новых полей не ломаем.
            continue
        try:
            value = Decimal(raw)
            if value < min_v or value > max_v or value.as_tuple().exponent < -places:
                raise InvalidOperation
            values[key] = str(calc.q4(value) if key == "default_tariff" else calc.q2(value))
        except InvalidOperation:
            errors.append(f"{label}: число от {min_v} до {max_v} (до {places} знаков после запятой).")

    template_keys = (
        "name",
        "period_label",
        "title",
        "payment_for",
        "due_date",
        "periods",
        "comment",
        "submitted",
        "total_due",
        "details",
        "shortfall",
        "charged",
        "paid",
        "consumption",
        "reading",
        "balance",
    )
    for key in DEFAULT_TEMPLATES:
        if key not in form:
            # Совместимость: если форма не прислала новый шаблон, оставляем текущее значение.
            continue
        text = (form.get(key) or "").strip()
        if not text:
            errors.append("Шаблон сообщения не может быть пустым.")
            continue
        if len(text) > 3500:
            errors.append("Шаблон сообщения слишком длинный (максимум 3500 символов).")
            continue
        try:
            list(text.format_map({k: "" for k in template_keys}).split())
        except (ValueError, IndexError, KeyError):
            errors.append("В шаблоне сообщения ошибка в фигурных скобках. Пример: {name}, {period_label}.")
            continue
        values[key] = text

    if errors:
        return False, " ".join(errors[:4])

    for key, value in values.items():
        if key in EDITABLE_SETTING_KEYS:
            set_setting(db, key, value)
    audit(db, actor, "settings_updated", "settings", "", f"keys={','.join(sorted(values))}")
    db.commit()
    ensure_periods(db)
    return True, "Настройки сохранены."


def change_admin_password(db: Session, username: str, current_password: str, new_password: str) -> tuple[bool, str]:
    admin = db.scalar(select(AdminUser).where(AdminUser.username == username))
    if admin is None:
        return False, "Администратор не найден."
    if not verify_password(current_password or "", admin.password_hash):
        return False, "Текущий пароль указан неверно."
    if len(new_password or "") < 8:
        return False, "Новый пароль должен быть не короче 8 символов."
    admin.password_hash = hash_password(new_password)
    audit(db, username, "admin_password_changed", "admin", admin.id)
    db.commit()
    return True, "Пароль изменён."
