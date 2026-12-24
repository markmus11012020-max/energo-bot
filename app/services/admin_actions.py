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
    Owner,
    Payment,
    Period,
    StoredFile,
    Submission,
)
from ..security import hash_password, verify_password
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


def _cancel_drafts(db: Session, payment_ids: list[int]) -> None:
    if not payment_ids:
        return
    drafts = db.scalars(
        select(Submission).where(Submission.payment_id.in_(payment_ids), Submission.status == SUB_DRAFT)
    ).all()
    draft_ids = []
    for draft in drafts:
        draft.status = SUB_CANCELLED
        draft_ids.append(draft.id)
    states = db.scalars(select(DialogState).where(DialogState.payment_id.in_(payment_ids))).all()
    for state in states:
        state.state = STATE_IDLE
        state.payment_id = None
        state.submission_id = None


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
        payment.amount = amount
        payment.admin_comment = comment
        audit(db, actor, "payment_saved", "payment", payment.id, f"amount={amount}, comment_len={len(comment)}")
        db.commit()
        return True, "Сумма и комментарий сохранены."

    if action == "confirm":
        payment.amount = amount
        payment.admin_comment = comment
        payment.status = STATUS_CONFIRMED
        payment.confirmed_at = now
        _cancel_drafts(db, [payment.id])
        latest = _latest_reviewable_submission(payment)
        if latest is not None:
            latest.status = SUB_CONFIRMED
            latest.reviewed_at = now
            latest.review_comment = comment
        audit(db, actor, "payment_confirmed", "payment", payment.id, f"{old_status} -> confirmed; amount={amount}")
        db.commit()
        return True, "Оплата подтверждена. Напоминания остановлены."

    if action == "reject":
        if not comment:
            return False, "Для отклонения укажите комментарий с причиной — он уйдёт собственнику."
        payment.amount = amount
        payment.admin_comment = comment
        payment.status = STATUS_REJECTED
        payment.confirmed_at = None
        _cancel_drafts(db, [payment.id])
        latest = _latest_reviewable_submission(payment)
        if latest is not None:
            latest.status = SUB_REJECTED
            latest.reviewed_at = now
            latest.review_comment = comment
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
        payment.amount = amount
        payment.admin_comment = comment
        payment.status = STATUS_EXEMPT
        payment.confirmed_at = None
        _cancel_drafts(db, [payment.id])
        audit(db, actor, "payment_exempt", "payment", payment.id, f"{old_status} -> exempt")
        db.commit()
        return True, "Собственник освобождён от оплаты за этот период. Напоминания остановлены."

    if action == "reset":
        payment.amount = amount
        payment.admin_comment = ""
        payment.status = STATUS_PENDING
        payment.confirmed_at = None
        _cancel_drafts(db, [payment.id])
        audit(db, actor, "payment_reset", "payment", payment.id, f"{old_status} -> pending")
        db.commit()
        return True, "Статус сброшен в «Не сдал». Напоминания возобновятся по графику."

    return False, "Неизвестное действие."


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
    was_payer = owner.is_payer
    owner.full_name = full_name
    owner.unit = (unit or "").strip()[:120]
    owner.share = (share or "").strip()[:60]
    owner.is_payer = is_payer
    owner.is_admin = is_admin
    owner.notes = (notes or "").strip()[:1000]
    db.flush()
    if is_payer and not was_payer:
        add_payments_for_owner(db, owner)
    audit(db, actor, "owner_updated", "owner", owner.id, f"{full_name}; payer={is_payer}; admin={is_admin}")
    db.commit()
    return True, "Данные собственника сохранены."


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

    for key in DEFAULT_TEMPLATES:
        text = (form.get(key) or "").strip()
        if not text:
            errors.append("Шаблон сообщения не может быть пустым.")
            continue
        if len(text) > 3500:
            errors.append("Шаблон сообщения слишком длинный (максимум 3500 символов).")
            continue
        try:
            list(text.format_map({k: "" for k in ("name", "period_label", "title", "payment_for", "due_date", "periods", "comment", "submitted", "total_due")}).split())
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
