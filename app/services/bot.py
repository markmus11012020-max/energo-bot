from __future__ import annotations

import json
import logging
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import (
    KIND_CONFIRMED,
    KIND_PAYMENT_ACK,
    KIND_RECEIVED,
    KIND_UNDERPAID,
    PERIOD_STATUS_OPEN,
    STATE_AWAIT_AMOUNT,
    STATE_AWAIT_METER,
    STATE_AWAIT_READING,
    STATE_AWAIT_RECEIPT,
    STATE_IDLE,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_EXEMPT,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_REJECTED,
    STATUS_UNDERPAID,
    SUB_CANCELLED,
    SUB_CONFIRMED,
    SUB_DRAFT,
    SUB_KIND_ADDITIONAL,
    SUB_KIND_SUBMISSION,
    SUB_RECEIVED,
    utcnow,
)
from ..models import DialogState, Meter, MeterReading, Owner, Payment, Period, Submission
from . import billing, calc
from . import payments as payments_service
from . import requisites as requisites_service
from .files import (
    AttachmentRef,
    FileValidationError,
    extract_attachment_refs,
    save_submission_file,
    sniff_mime,
)
from .invites import find_owner_by_invite_token, find_owner_by_max_user_id
from .max_client import MaxApiError, MaxClient, cb_button, link_button
from .notifications import dedup_exists, send_dm
from .periods import (
    format_date_ru,
    next_period_to_open,
    period_label,
    period_mop,
    period_tariff,
    pick_display_period,
)
from .settings_service import (
    get_setting,
    now_local,
    to_local_naive,
)
from .templates import render_template

logger = logging.getLogger(__name__)

PAGE_SIZE_MY_PAYMENTS = 8
MAX_ADMIN_PERIOD_BUTTONS = 6

INVITE_NEEDED_TEXT = (
    "Этот бот предназначен для учёта оплаты электроэнергии.\n"
    "Откройте персональную ссылку-приглашение от администратора — "
    "после этого здесь появится ваше меню."
)


# ---------------------------------------------------------------------------
# Вспомогательные функции отправки
# ---------------------------------------------------------------------------

def _send_raw(
    max_client: MaxClient,
    user_id: int | None,
    text: str,
    buttons=None,
    *,
    image_url: str | None = None,
) -> None:
    if not user_id:
        return
    try:
        if image_url:
            max_client.send_message(int(user_id), text, buttons=buttons, image_url=image_url)
        else:
            max_client.send_message(int(user_id), text, buttons=buttons)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось отправить сообщение пользователю %s: %s", user_id, exc)


def _touch_owner(db: Session, owner: Owner) -> None:
    owner.last_seen_at = utcnow()
    if owner.dm_unavailable:
        owner.dm_unavailable = False
        owner.dm_error = ""


def _get_state(db: Session, owner: Owner) -> DialogState:
    state = db.get(DialogState, owner.id)
    if state is None:
        state = DialogState(owner_id=owner.id, state=STATE_IDLE, context="")
        db.add(state)
        db.flush()
    return state


def _load_context(state: DialogState) -> dict:
    try:
        data = json.loads(state.context or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _save_context(state: DialogState, context: dict) -> None:
    state.context = json.dumps(context, ensure_ascii=False)


def _reset_state(db: Session, owner: Owner) -> None:
    state = _get_state(db, owner)
    state.state = STATE_IDLE
    state.payment_id = None
    state.submission_id = None
    state.context = ""
    db.flush()


def _cancel_drafts(db: Session, owner: Owner) -> None:
    drafts = db.scalars(
        select(Submission)
        .join(Submission.payment)
        .where(Payment.owner_id == owner.id, Submission.status == SUB_DRAFT)
    ).all()
    for draft in drafts:
        draft.status = SUB_CANCELLED
        draft.is_current = False
    db.flush()


def _file_exists(db: Session, submission_id: int, kind: str) -> bool:
    from ..models import StoredFile

    return (
        db.scalar(
            select(StoredFile.id)
            .where(StoredFile.submission_id == submission_id, StoredFile.kind == kind)
            .limit(1)
        )
        is not None
    )


def _active_meters(db: Session, owner: Owner) -> list[Meter]:
    return list(
        db.scalars(
            select(Meter)
            .where(Meter.owner_id == owner.id, Meter.is_active.is_(True))
            .order_by(Meter.sort_order, Meter.id)
        ).all()
    )


def _admin_panel_url(settings: Settings, path: str = "/admin") -> str:
    return f"{settings.normalized_base_url}{path}"


# ---------------------------------------------------------------------------
# Меню и статические разделы
# ---------------------------------------------------------------------------

def _menu_buttons(owner: Owner, settings: Settings) -> list[list[dict]]:
    rows: list[list[dict]] = []
    if owner.is_payer:
        rows.append([cb_button("Сдать чек и показания", "menu:pay")])
    payments_payload = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    rows.append(
        [
            cb_button("Данные о платежах", payments_payload),
            cb_button("Реквизиты", "menu:requisites"),
        ]
    )
    rows.append(
        [
            cb_button("Общая сводка", "menu:summary"),
            cb_button("Помощь", "menu:help"),
        ]
    )
    if owner.is_admin:
        rows.append([cb_button("Последние показания", "adm:readings_list")])
        rows.append([link_button("Открыть панель", _admin_panel_url(settings))])
    return rows


def _menu_text(owner: Owner) -> str:
    lines = [f"Здравствуйте, {owner.full_name}!"]
    if owner.is_payer:
        lines.append(
            "Это бот учёта оплаты электроэнергии. Здесь можно сдать чек и фото показаний, "
            "ввести показание и сумму из чека, посмотреть свои платежи и реквизиты с QR-кодом."
        )
    else:
        lines.append("Это бот учёта оплаты электроэнергии.")
    if owner.is_admin:
        lines.append("Вам доступен просмотр данных о платежах всех собственников.")
    lines.extend(["", "Выберите действие:"])
    return "\n".join(lines)


def _send_menu(db: Session, owner: Owner, max_client: MaxClient, settings: Settings, prefix: str = "") -> None:
    text = (prefix + "\n\n" if prefix else "") + _menu_text(owner)
    _send_raw(max_client, owner.max_user_id, text, _menu_buttons(owner, settings))


def _help_text(db: Session, owner: Owner, settings: Settings) -> str:
    lines = [
        "Как сдать данные:",
        "1. Нажмите «Сдать чек и показания» и выберите период.",
        "2. Пришлите чек (фото или PDF).",
        "3. Пришлите фото показаний счётчика.",
        "4. Введите показания числом (если счётчиков несколько — по очереди).",
        "5. Введите сумму из чека — бот сверит её с начислением.",
        "",
        "Как считаем: расход × тариф + МОП 400 ₽ за период (МОП начисляется один раз "
        "за период, даже при нулевом расходе и при доплате).",
        "Допуск при сверке: max(15 ₽, 1% от суммы к оплате).",
        "Недоплата в пределах допуска — «Подтверждено», разница уходит в баланс. "
        "Больше допуска — «Недоплата»; сообщение о ней приходит один раз, повторных напоминаний нет.",
        "Показание ниже предыдущего или резкое расхождение — данные уходят администратору на проверку.",
        "",
        "Исправить данные можно в любой момент: прежние версии сохраняются, исправление проверяет администратор.",
        "Кнопка «Реквизиты» — полные реквизиты и постоянный QR-код без суммы.",
        "",
        "Напоминания приходят 5 и 10 числа, после 15 числа — каждые 3 дня, пока данные не сданы.",
    ]
    contact = get_setting(db, "admin_contact", "").strip()
    if contact:
        lines.extend(["", f"Связь с администратором: {contact}"])
    if owner.is_admin:
        lines.extend(["", f"Панель администратора: {_admin_panel_url(settings)}"])
    return "\n".join(lines)


def _send_help(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    rows = [[cb_button("Реквизиты", "menu:requisites"), cb_button("В меню", "menu:main")]]
    if owner.is_admin:
        rows[0].append(link_button("Открыть панель", _admin_panel_url(settings)))
    _send_raw(max_client, owner.max_user_id, _help_text(db, owner, settings), rows)


def _send_requisites(
    db: Session, owner: Owner, max_client: MaxClient, settings: Settings
) -> None:
    req = requisites_service.get_requisites(db)
    text = requisites_service.requisites_text(req)
    if owner.is_payer:
        text += (
            "\n\nСумма к оплате за текущий период — в разделе «Данные о платежах». "
            "QR-код постоянный: сумма в него не зашита."
        )
    qr_url = requisites_service.qr_public_url(settings.normalized_base_url, req)
    page_url = requisites_service.qr_page_url(settings.normalized_base_url, req)
    rows: list[list[dict]] = [[link_button("Открыть страницу с QR", page_url)]]
    payments_payload = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    rows.append([cb_button("Данные о платежах", payments_payload), cb_button("В меню", "menu:main")])
    _send_raw(max_client, owner.max_user_id, text, rows, image_url=qr_url)


def _send_public_summary(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    today = now_local(db).date()
    period = pick_display_period(db, today)
    if period is None:
        _send_raw(
            max_client,
            owner.max_user_id,
            "Периоды оплаты ещё не созданы. Обратитесь к администратору.",
            [[cb_button("В меню", "menu:main")]],
        )
        return
    summary = payments_service.summary_for_period(db, period.id)
    text = payments_service.public_summary_text(period, summary, today)
    rows = []
    pay_row = []
    if owner.is_payer:
        pay_row.append(cb_button("Сдать чек и показания", "menu:pay"))
    pay_row.append(cb_button("Реквизиты", "menu:requisites"))
    pay_row.append(cb_button("В меню", "menu:main"))
    rows.append(pay_row)
    _send_raw(max_client, owner.max_user_id, text, rows)


def _send_my_payments(
    db: Session, owner: Owner, max_client: MaxClient, settings: Settings, offset: int = 0
) -> None:
    if not owner.is_payer:
        _send_menu(db, owner, max_client, settings, "Вы не отмечены как плательщик.")
        return
    all_payments = payments_service.owner_payments(db, owner.id)
    if not all_payments:
        _send_menu(db, owner, max_client, settings, "Записей о платежах пока нет.")
        return
    chunk = all_payments[offset : offset + PAGE_SIZE_MY_PAYMENTS]
    try:
        latest_info = billing.latest_submitted_info(db, owner)
        latest_line = f"Справочно последние сданные показания: {latest_info['brief']}"
    except Exception:  # noqa: BLE001
        latest_line = ""
    lines = ["Ваши платежи:"]
    if latest_line:
        lines.append(latest_line)
    lines.append("")
    for payment in chunk:
        submitted_local = None
        submission = payments_service.latest_submission(payment)
        if submission is not None and submission.submitted_at is not None:
            submitted_local = to_local_naive(db, submission.submitted_at)
        elif payment.last_submission_at is not None:
            submitted_local = to_local_naive(db, payment.last_submission_at)
        last_paid = None
        if payment.status != STATUS_CONFIRMED:
            try:
                info = billing.last_paid_info(db, payment)
                if info.get("source") in ("period", "base") and (
                    info.get("reading") is not None or info.get("kwh") is not None
                ):
                    last_paid = info
            except Exception:  # noqa: BLE001
                last_paid = None
        lines.append(payments_service.owner_payment_line(payment, submitted_local, last_paid=last_paid))
    if not chunk:
        lines.append("Записей на этой странице нет.")
    rows: list[list[dict]] = []
    if offset + PAGE_SIZE_MY_PAYMENTS < len(all_payments):
        rows.append([cb_button("Показать ещё", f"my:more:{offset + PAGE_SIZE_MY_PAYMENTS}")])
    bottom: list[dict] = []
    if owner.is_payer:
        bottom.append(cb_button("Сдать чек и показания", "menu:pay"))
    bottom.append(cb_button("Реквизиты", "menu:requisites"))
    bottom.append(cb_button("В меню", "menu:main"))
    rows.append(bottom)
    _send_raw(max_client, owner.max_user_id, "\n".join(lines), rows)


def _send_admin_payments(
    db: Session,
    owner: Owner,
    max_client: MaxClient,
    settings: Settings,
    period_id: int | None = None,
) -> None:
    if not owner.is_admin:
        _send_my_payments(db, owner, max_client, settings, 0)
        return
    today = now_local(db).date()
    period = db.get(Period, period_id) if period_id else pick_display_period(db, today)
    if period is None:
        _send_raw(
            max_client,
            owner.max_user_id,
            "Периоды оплаты ещё не созданы. Откройте панель администратора.",
            [[cb_button("В меню", "menu:main")]],
        )
        return
    payments = payments_service.get_payments_for_period(db, period.id)
    summary = payments_service.summary_for_period(db, period.id)
    text = payments_service.admin_summary_text(period, summary, payments, today, db=db)
    rows: list[list[dict]] = []
    periods = list(db.scalars(select(Period).order_by(Period.due_date.desc()).limit(MAX_ADMIN_PERIOD_BUTTONS)).all())
    period_buttons = [
        cb_button(
            f"{p.title}{' (закрыт)' if p.status != PERIOD_STATUS_OPEN else ''}",
            f"adm:period:{p.id}",
        )
        for p in periods
    ]
    for idx in range(0, len(period_buttons), 2):
        rows.append(period_buttons[idx : idx + 2])
    rows.append(
        [
            cb_button("Последние показания", "adm:readings_list"),
            link_button("Открыть панель", _admin_panel_url(settings)),
        ]
    )
    rows.append(
        [
            link_button("Очередь проверки", _admin_panel_url(settings, "/admin/review")),
            cb_button("В меню", "menu:main"),
        ]
    )
    _send_raw(max_client, owner.max_user_id, text, rows)


def _admin_reading_buttons_label(name: str, limit: int = 22) -> str:
    name = (name or "").strip()
    if len(name) <= limit:
        return f"Показания: {name}"
    return f"Показания: {name[: limit - 1]}…"


def _send_admin_readings_list(
    db: Session, owner: Owner, max_client: MaxClient, settings: Settings
) -> None:
    if not owner.is_admin:
        _send_menu(db, owner, max_client, settings)
        return
    payers = list(
        db.scalars(select(Owner).where(Owner.is_payer.is_(True)).order_by(Owner.full_name)).all()
    )
    lines = ["Последние сданные показания (справочно):", ""]
    buttons: list[dict] = []
    for payer in payers:
        info = billing.latest_submitted_info(db, payer)
        lines.append(f"• {payer.full_name}: {info['brief']}")
        buttons.append(cb_button(_admin_reading_buttons_label(payer.full_name), f"adm:readings:{payer.id}"))
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([cb_button("В меню", "menu:main")])
    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3770].rstrip() + "\n… Сокращено; откройте панель."
    _send_raw(max_client, owner.max_user_id, text, rows)


def _send_admin_owner_readings(
    db: Session, owner: Owner, target_owner_id: int, max_client: MaxClient, settings: Settings
) -> None:
    if not owner.is_admin:
        _send_menu(db, owner, max_client, settings)
        return
    target = db.get(Owner, target_owner_id)
    if target is None:
        _send_raw(max_client, owner.max_user_id, "Собственник не найден.", [[cb_button("В меню", "menu:main")]])
        return
    info = billing.latest_submitted_info(db, target)
    lines = [f"Последние сданные показания · {target.full_name}", ""]
    if info["source"] == "submission":
        lines.append(f"Период: {period_label(info['period'])}")
        when = info["submitted_at"].strftime("%d.%m.%Y %H:%M") if info["submitted_at"] else "—"
        lines.append(f"Сдано: {when} · {info['status_label']}")
        lines.append("")
        for it in info["items"]:
            prev = it["previous"] if it["previous"] is not None else "—"
            cur = it["current"] if it["current"] is not None else "—"
            kwh_item = it["consumption"] if it["consumption"] is not None else "—"
            lines.append(f"• {it['meter_name']}: {prev} → {cur} · расход {kwh_item} кВт·ч")
            if it["check_note"]:
                lines.append(f"  {it['check_note']}")
        if len(info["items"]) > 1:
            lines.append(
                f"Итого показание: {info['reading_sum'] if info['reading_sum'] is not None else '—'} · "
                f"расход {info['kwh'] if info['kwh'] is not None else '—'} кВт·ч"
            )
        lines.append("")
        lines.append(f"Сумма чека: {calc.format_money_ru(info['submission'].amount_declared)}")
        pay = info.get("payment")
        if pay is not None:
            lines.append(
                f"Оплата: {STATUS_LABELS.get(pay.status, pay.status)} · начислено {calc.format_money_ru(pay.charge)} · "
                f"оплачено {calc.format_money_ru(pay.paid_total)} · баланс {calc.format_money_ru(pay.balance_out)}"
            )
    elif info["source"] == "base":
        lines.append("Сдач в боте ещё не было. Базовые показания из Excel:")
        lines.append("")
        for it in info["items"]:
            cur = it["current"] if it["current"] is not None else "—"
            lines.append(f"• {it['meter_name']}: {cur}")
        if info["brief"]:
            lines.append("")
            lines.append(info["brief"])
    else:
        lines.append("Показания ещё не заданы.")
    rows: list[list[dict]] = []
    pay = info.get("payment")
    if pay is not None:
        rows.append([link_button("Открыть в панели", _admin_panel_url(settings, f"/admin/payments/{pay.id}"))])
    rows.append([link_button("Все показания", _admin_panel_url(settings, f"/admin/owners/{target.id}/readings"))])
    rows.append([cb_button("К списку", "adm:readings_list"), cb_button("В меню", "menu:main")])
    _send_raw(max_client, owner.max_user_id, "\n".join(lines), rows)


# ---------------------------------------------------------------------------
# Привязка и приветствие
# ---------------------------------------------------------------------------

def _welcome_prefix(owner: Owner) -> str:
    if owner.is_admin and not owner.is_payer:
        return "Вы подключены как администратор."
    if owner.is_admin and owner.is_payer:
        return "Вы подключены как собственник и администратор."
    return "Регистрация завершена."


def _bind_and_greet(
    db: Session,
    max_client: MaxClient,
    settings: Settings,
    user: dict,
    payload: str | None = None,
) -> None:
    user_id = int(user.get("user_id") or 0)
    if not user_id:
        return

    owner = find_owner_by_max_user_id(db, user_id)
    if owner is not None:
        _touch_owner(db, owner)
        db.flush()
        _send_menu(db, owner, max_client, settings)
        return

    token = (payload or "").strip()
    if token:
        owner = find_owner_by_invite_token(db, token)
        if owner is not None:
            if owner.max_user_id is None:
                owner.max_user_id = user_id
                owner.linked_at = utcnow()
                owner.last_seen_at = utcnow()
                owner.dm_unavailable = False
                owner.dm_error = ""
                db.flush()
                _send_menu(db, owner, max_client, settings, _welcome_prefix(owner))
                return
            _send_raw(
                max_client,
                user_id,
                "Эта ссылка уже использована другим аккаунтом MAX. "
                "Попросите администратора выдать новую персональную ссылку.",
            )
            return
        _send_raw(
            max_client,
            user_id,
            "Ссылка недействительна или устарела. Попросите администратора выдать новую ссылку.",
        )
        return

    _send_raw(max_client, user_id, INVITE_NEEDED_TEXT)


# ---------------------------------------------------------------------------
# Сдача чека, показаний и суммы; доплата и переподача
# ---------------------------------------------------------------------------

def _draft_for_payment(db: Session, payment_id: int) -> Submission | None:
    return db.scalar(
        select(Submission)
        .where(Submission.payment_id == payment_id, Submission.status == SUB_DRAFT)
        .order_by(Submission.attempt_no.desc())
        .limit(1)
    )


def _next_attempt_no(db: Session, payment_id: int) -> int:
    attempts = db.scalars(select(Submission.attempt_no).where(Submission.payment_id == payment_id)).all()
    return (max(attempts) if attempts else 0) + 1


def _start_pay_flow(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    if not owner.is_payer:
        _send_menu(db, owner, max_client, settings, "Вы не отмечены как плательщик.")
        return
    today = now_local(db).date()
    eligible = payments_service.eligible_payments_for_owner(db, owner, today)
    if not eligible:
        next_period = next_period_to_open(db, today)
        if next_period is not None:
            prefix = (
                "Сейчас нет открытых периодов для сдачи.\n"
                f"Следующий период откроется {format_date_ru(next_period.opens_at)} "
                f"({next_period.title}, оплата за {next_period.payment_for})."
            )
        else:
            prefix = "Сейчас нет открытых периодов для сдачи данных."
        _send_menu(db, owner, max_client, settings, prefix)
        return
    if len(eligible) == 1:
        _begin_payment(db, owner, eligible[0].id, max_client, settings)
        return
    buttons: list[list[dict]] = []
    for payment in eligible:
        label = period_label(payment.period)
        if payment.status in (STATUS_CONFIRMED, STATUS_UNDERPAID, STATUS_DATA_RECEIVED, STATUS_REJECTED):
            label += " — сдать заново / исправить"
        elif payment.status == STATUS_PENDING:
            label += " — сдать"
        buttons.append([cb_button(label, f"pay:period:{payment.id}")])
    buttons.append([cb_button("Отмена", "pay:cancel")])
    _send_raw(
        max_client,
        owner.max_user_id,
        "Выберите период, за который хотите сдать чек и показания:",
        buttons,
    )


def _begin_payment(
    db: Session, owner: Owner, payment_id: int, max_client: MaxClient, settings: Settings
) -> None:
    payment = payments_service.get_payment_full(db, payment_id)
    today = now_local(db).date()
    if (
        payment is None
        or payment.owner_id != owner.id
        or not owner.is_payer
        or payment.period.status != PERIOD_STATUS_OPEN
        or payment.period.opens_at > today
        or payment.status == STATUS_EXEMPT
    ):
        _send_menu(db, owner, max_client, settings, "Этот период сейчас недоступен для сдачи.")
        return

    _cancel_drafts(db, owner)
    billing.ensure_meter_for_owner(db, owner)
    existing_current = billing.current_full_submission(payment)
    is_correction = existing_current is not None or payment.status in (STATUS_CONFIRMED, STATUS_UNDERPAID)
    draft = Submission(
        payment_id=payment.id,
        attempt_no=_next_attempt_no(db, payment.id),
        kind=SUB_KIND_SUBMISSION,
        status=SUB_DRAFT,
        is_current=False,
        is_correction=is_correction,
    )
    db.add(draft)
    db.flush()
    state = _get_state(db, owner)
    state.payment_id = payment.id
    state.submission_id = draft.id
    state.state = STATE_AWAIT_RECEIPT
    _save_context(state, {"kind": SUB_KIND_SUBMISSION, "submission_id": draft.id, "is_correction": is_correction})
    db.flush()

    lines: list[str] = []
    if payment.status == STATUS_REJECTED and (payment.admin_comment or "").strip():
        lines.append("Предыдущая попытка отклонена: " + payment.admin_comment.strip())
        lines.append("")
    if is_correction:
        lines.append(f"Повторная сдача / исправление данных за {payment.period.payment_for} — {payment.period.title}.")
        lines.append("Прежняя версия сохранится в истории. Исправление проверит администратор.")
    else:
        lines.append(f"Оплата за {payment.period.payment_for} — {payment.period.title}.")
    lines.append(f"Срок оплаты: до {format_date_ru(payment.period.due_date)}.")
    lines.append("")
    lines.append("Шаг 1 из 4: пришлите чек (фото или PDF).")
    lines.append("Далее: фото показаний счётчика, показания числом и сумма из чека.")
    _send_raw(
        max_client,
        owner.max_user_id,
        "\n".join(lines),
        [[cb_button("Отмена", "pay:cancel")]],
    )


def _begin_additional_payment(
    db: Session, owner: Owner, payment_id: int, max_client: MaxClient, settings: Settings
) -> None:
    payment = payments_service.get_payment_full(db, payment_id)
    today = now_local(db).date()
    if (
        payment is None
        or payment.owner_id != owner.id
        or not owner.is_payer
        or payment.period.status != PERIOD_STATUS_OPEN
        or payment.period.opens_at > today
        or payment.status == STATUS_EXEMPT
        or billing.current_full_submission(payment) is None
    ):
        _send_menu(db, owner, max_client, settings, "Доплата по этому периоду сейчас недоступна.")
        return
    _cancel_drafts(db, owner)
    draft = Submission(
        payment_id=payment.id,
        attempt_no=_next_attempt_no(db, payment.id),
        kind=SUB_KIND_ADDITIONAL,
        status=SUB_DRAFT,
        is_current=False,
        is_correction=False,
    )
    db.add(draft)
    db.flush()
    state = _get_state(db, owner)
    state.payment_id = payment.id
    state.submission_id = draft.id
    state.state = STATE_AWAIT_RECEIPT
    _save_context(state, {"kind": SUB_KIND_ADDITIONAL, "submission_id": draft.id})
    db.flush()
    lines = [
        f"Доплата за {payment.period.payment_for} — {payment.period.title}.",
        "МОП 400 ₽ повторно не начисляется — второй платёж внутри периода идёт в счёт той же суммы.",
        "",
        "Шаг 1 из 2: пришлите чек (фото или PDF).",
    ]
    _send_raw(
        max_client,
        owner.max_user_id,
        "\n".join(lines),
        [[cb_button("Отмена", "pay:cancel")]],
    )


def _fetch_attachment(download_func, ref: AttachmentRef) -> bytes:
    try:
        data, _declared_mime = download_func(ref.url)
    except FileValidationError:
        raise
    except MaxApiError as exc:
        if exc.status_code == 413:
            raise FileValidationError("Файл больше 20 МБ") from exc
        raise FileValidationError("Не удалось скачать файл из MAX. Попробуйте отправить ещё раз.") from exc
    except Exception as exc:  # noqa: BLE001
        raise FileValidationError("Не удалось скачать файл из MAX. Попробуйте отправить ещё раз.") from exc
    if not data:
        raise FileValidationError("Файл пустой")
    return data


def _save_meter_photo(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    settings: Settings,
    ref: AttachmentRef,
    download_func,
) -> None:
    data = _fetch_attachment(download_func, ref)
    mime = sniff_mime(data, ref.declared_mime, ref.filename)
    if not mime.startswith("image/"):
        raise FileValidationError("Нужно фото показаний счётчика (JPG, PNG, WEBP, HEIC), а не PDF")
    save_submission_file(
        db,
        settings,
        owner=owner,
        payment=payment,
        submission=submission,
        kind="meter",
        data=data,
        original_name=ref.filename,
    )
    submission.meter_received_at = utcnow()
    db.flush()


def _send_reading_prompt(
    db: Session, owner: Owner, payment: Payment, state: DialogState, max_client: MaxClient
) -> None:
    ctx = _load_context(state)
    meter_ids = ctx.get("meter_ids") or []
    index = int(ctx.get("reading_index") or 0)
    if index >= len(meter_ids):
        return
    meter = db.get(Meter, int(meter_ids[index]))
    if meter is None:
        return
    previous = billing.previous_reading_for_meter(db, meter, payment.period)
    total = len(meter_ids)
    lines = [f"Шаг 3 из 4: введите показание счётчика «{meter.name}»" + (f" ({index + 1} из {total})" if total > 1 else "") + "."]
    if previous is not None:
        lines.append(f"Предыдущее показание: {previous}.")
    else:
        lines.append("Предыдущее показание не задано — после ввода данные уйдут на проверку администратору.")
    lines.append("Пришлите только число, например 6304 или 6304,5.")
    _send_raw(max_client, owner.max_user_id, "\n".join(lines), [[cb_button("Отмена", "pay:cancel")]])


def _proceed_after_meter(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    max_client: MaxClient,
    settings: Settings,
) -> None:
    meters = _active_meters(db, owner)
    if not meters:
        meters = [billing.ensure_meter_for_owner(db, owner)]
    ctx = _load_context(state)
    ctx.update(
        {
            "kind": SUB_KIND_SUBMISSION,
            "meter_ids": [m.id for m in meters],
            "readings": {},
            "reading_index": 0,
        }
    )
    state.state = STATE_AWAIT_READING
    _save_context(state, ctx)
    db.flush()
    _send_reading_prompt(db, owner, payment, state, max_client)


def _preliminary_reading_text(db: Session, payment: Payment, ctx: dict) -> str:
    meter_ids = ctx.get("meter_ids") or []
    values = ctx.get("readings") or {}
    total_kwh = Decimal("0")
    valid = bool(meter_ids)
    for meter_id in meter_ids:
        meter = db.get(Meter, int(meter_id))
        if meter is None:
            valid = False
            break
        raw = values.get(str(meter_id))
        value = calc.parse_reading(raw if isinstance(raw, str) else str(raw))
        if value is None:
            valid = False
            break
        previous = billing.previous_reading_for_meter(db, meter, payment.period)
        if previous is None or value < previous:
            valid = False
            break
        total_kwh += value - previous
    if not valid:
        return "Показания приняты."
    tariff = period_tariff(db, payment.period)
    mop = period_mop(db, payment.period)
    charge = calc.period_charge(total_kwh, tariff, mop)
    return (
        f"Показания приняты: расход {calc.q2(total_kwh)} кВт·ч.\n"
        f"Начисление за период: {calc.q2(total_kwh)} × {tariff} ₽ + МОП {calc.format_money_ru(mop)} = "
        f"{calc.format_money_ru(charge)}."
    )


def _send_amount_prompt(
    db: Session, owner: Owner, payment: Payment, state: DialogState, max_client: MaxClient
) -> None:
    ctx = _load_context(state)
    if ctx.get("kind") == SUB_KIND_ADDITIONAL:
        text = "Шаг 2 из 2: введите сумму из чека, ₽ (только число, например 500 или 500,50)."
    else:
        pre = _preliminary_reading_text(db, payment, ctx)
        text = (
            f"{pre}\n\n"
            "Шаг 4 из 4: введите сумму из чека, ₽ (только число, например 1596,25)."
        )
    _send_raw(max_client, owner.max_user_id, text, [[cb_button("Отмена", "pay:cancel")]])


def _handle_reading_input(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    text: str,
    max_client: MaxClient,
    settings: Settings,
) -> None:
    ctx = _load_context(state)
    meter_ids = ctx.get("meter_ids") or []
    index = int(ctx.get("reading_index") or 0)
    if index >= len(meter_ids):
        _reset_state(db, owner)
        _send_menu(db, owner, max_client, settings, "Что-то пошло не так. Начните сдачу заново.")
        return
    meter = db.get(Meter, int(meter_ids[index]))
    value = calc.parse_reading(text)
    if value is None:
        lines = [f"Введите показание счётчика «{meter.name if meter else ''}» числом, например 6304 или 6304,5."]
        _send_raw(max_client, owner.max_user_id, "\n".join(lines), [[cb_button("Отмена", "pay:cancel")]])
        return
    readings = dict(ctx.get("readings") or {})
    readings[str(meter_ids[index])] = str(value)
    ctx["readings"] = readings
    ctx["reading_index"] = index + 1
    _save_context(state, ctx)
    if ctx["reading_index"] < len(meter_ids):
        db.flush()
        _send_reading_prompt(db, owner, payment, state, max_client)
        return
    state.state = STATE_AWAIT_AMOUNT
    db.flush()
    _send_amount_prompt(db, owner, payment, state, max_client)


def _handle_amount_input(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    text: str,
    max_client: MaxClient,
    settings: Settings,
) -> None:
    amount = calc.parse_money(text)
    if amount is None:
        _send_raw(
            max_client,
            owner.max_user_id,
            "Введите сумму из чека числом, например 1596,25 (без букв и лишних знаков).",
            [[cb_button("Отмена", "pay:cancel")]],
        )
        return
    _finalize_submission(db, owner, payment, submission, state, max_client, settings, amount)


def _handle_file_upload(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    refs: list[AttachmentRef],
    max_client: MaxClient,
    settings: Settings,
    download_func,
) -> None:
    if not refs:
        _send_raw(
            max_client,
            owner.max_user_id,
            "Нужно прикрепить файл: фото или PDF. Попробуйте ещё раз.",
            [[cb_button("Отмена", "pay:cancel")]],
        )
        return
    ctx = _load_context(state)
    kind = ctx.get("kind") or submission.kind or SUB_KIND_SUBMISSION

    if state.state == STATE_AWAIT_RECEIPT:
        try:
            data = _fetch_attachment(download_func, refs[0])
            save_submission_file(
                db,
                settings,
                owner=owner,
                payment=payment,
                submission=submission,
                kind="receipt",
                data=data,
                original_name=refs[0].filename,
            )
        except FileValidationError as exc:
            _send_raw(
                max_client,
                owner.max_user_id,
                f"Не удалось принять чек: {exc}.\nПришлите чек ещё раз (фото или PDF).",
                [[cb_button("Отмена", "pay:cancel")]],
            )
            return
        submission.receipt_received_at = utcnow()
        db.flush()

        if kind == SUB_KIND_ADDITIONAL:
            state.state = STATE_AWAIT_AMOUNT
            db.flush()
            _send_raw(
                max_client,
                owner.max_user_id,
                "Чек получен ✅",
                [[cb_button("Отмена", "pay:cancel")]],
            )
            _send_amount_prompt(db, owner, payment, state, max_client)
            return

        # Если в том же сообщении пришло два файла — второй пробуем принять как фото показаний.
        if len(refs) >= 2:
            try:
                _save_meter_photo(db, owner, payment, submission, settings, refs[1], download_func)
                _proceed_after_meter(db, owner, payment, submission, state, max_client, settings)
                return
            except FileValidationError as exc:
                state.state = STATE_AWAIT_METER
                state.payment_id = payment.id
                state.submission_id = submission.id
                db.flush()
                _send_raw(
                    max_client,
                    owner.max_user_id,
                    f"Чек получен ✅\nВторой файл не принят: {exc}.\n"
                    "Шаг 2 из 4: пришлите фото показаний счётчика.",
                    [[cb_button("Отмена", "pay:cancel")]],
                )
                return

        state.state = STATE_AWAIT_METER
        state.payment_id = payment.id
        state.submission_id = submission.id
        db.flush()
        _send_raw(
            max_client,
            owner.max_user_id,
            "Чек получен ✅\nШаг 2 из 4: пришлите фото показаний счётчика.",
            [[cb_button("Отмена", "pay:cancel")]],
        )
        return

    if state.state == STATE_AWAIT_METER:
        try:
            _save_meter_photo(db, owner, payment, submission, settings, refs[0], download_func)
        except FileValidationError as exc:
            _send_raw(
                max_client,
                owner.max_user_id,
                f"Не удалось принять фото показаний: {exc}.\n"
                "Пришлите фото показаний счётчика ещё раз.",
                [[cb_button("Отмена", "pay:cancel")]],
            )
            return
        _proceed_after_meter(db, owner, payment, submission, state, max_client, settings)


def _result_buttons(
    owner: Owner, payment: Payment, *, underpaid: bool = False, correction: bool = False
) -> list[list[dict]]:
    rows: list[list[dict]] = []
    if underpaid:
        rows.append(
            [
                cb_button("Доплатить", f"pay:extra:{payment.id}"),
                cb_button("Исправить данные", f"pay:period:{payment.id}"),
            ]
        )
    elif correction:
        rows.append([cb_button("Исправить данные", f"pay:period:{payment.id}")])
    payments_payload = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    rows.append([cb_button("Данные о платежах", payments_payload), cb_button("Реквизиты", "menu:requisites")])
    rows.append([cb_button("В меню", "menu:main")])
    return rows


def _result_template_values(db: Session, payment: Payment, owner: Owner) -> dict[str, str]:
    period = payment.period
    current_sub = billing.current_full_submission(payment)
    reading_sum, _ = billing.readings_summary(current_sub)
    shortfall = max(Decimal("0.00"), calc.q2((payment.due_total or Decimal("0")) - (payment.paid_total or Decimal("0"))))
    balance_text = calc.format_money_ru(payment.balance_out or Decimal("0"))
    return {
        "name": owner.full_name,
        "period_label": period_label(period),
        "title": period.title,
        "payment_for": period.payment_for,
        "due_date": format_date_ru(period.due_date),
        "details": billing.format_breakdown(db, payment, current_sub),
        "shortfall": calc.format_money_ru(shortfall).replace(" ₽", ""),
        "charged": calc.format_money_ru(payment.charge),
        "paid": calc.format_money_ru(payment.paid_total),
        "consumption": str(payment.consumption) if payment.consumption is not None else "—",
        "reading": str(reading_sum) if reading_sum is not None else "—",
        "balance": balance_text,
    }


def _send_submission_result(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    max_client: MaxClient,
    settings: Settings,
) -> None:
    values = _result_template_values(db, payment, owner)
    underpaid = payment.status == STATUS_UNDERPAID
    if payment.status == STATUS_CONFIRMED:
        text = render_template(get_setting(db, "tpl_confirmed"), values).strip()
        send_dm(
            db,
            max_client,
            owner,
            text,
            KIND_CONFIRMED,
            buttons=_result_buttons(owner, payment),
            payment=payment,
            period=payment.period,
        )
        return
    if underpaid:
        dedup_key = f"underpaid:{payment.id}"
        if not dedup_exists(db, dedup_key):
            text = render_template(get_setting(db, "tpl_underpaid"), values).strip()
            send_dm(
                db,
                max_client,
                owner,
                text,
                KIND_UNDERPAID,
                buttons=_result_buttons(owner, payment, underpaid=True),
                payment=payment,
                period=payment.period,
                dedup_key=dedup_key,
            )
        else:
            # Повторное сообщение о недоплате не отправляем — только подтверждаем, что чек учтён.
            text = (
                "Чек учтён ✅\n"
                "Данные обновлены. Актуальный расчёт и статус — в разделе «Данные о платежах»."
            )
            send_dm(
                db,
                max_client,
                owner,
                text,
                KIND_PAYMENT_ACK,
                buttons=_result_buttons(owner, payment),
                payment=payment,
                period=payment.period,
            )
        return

    # На проверке (подозрительное показание или исправление).
    text = render_template(get_setting(db, "tpl_review"), values).strip()
    send_dm(
        db,
        max_client,
        owner,
        text,
        KIND_RECEIVED,
        buttons=_result_buttons(owner, payment, correction=submission.is_correction),
        payment=payment,
        period=payment.period,
    )


def _finalize_submission(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    max_client: MaxClient,
    settings: Settings,
    amount: Decimal,
) -> None:
    ctx = _load_context(state)
    kind = submission.kind or SUB_KIND_SUBMISSION
    if kind == SUB_KIND_ADDITIONAL:
        submission.amount_declared = amount
        submission.status = SUB_CONFIRMED
        submission.submitted_at = utcnow()
        if submission.receipt_received_at is None:
            submission.receipt_received_at = submission.submitted_at
        db.flush()
    else:
        # Создаём строки показаний из введённых значений.
        meter_ids = ctx.get("meter_ids") or []
        values = ctx.get("readings") or {}
        if not meter_ids:
            _reset_state(db, owner)
            _send_menu(db, owner, max_client, settings, "Не удалось получить показания. Начните сдачу заново.")
            return
        for meter_id in meter_ids:
            meter = db.get(Meter, int(meter_id))
            if meter is None:
                continue
            raw_value = values.get(str(meter_id))
            current_value = calc.parse_reading(raw_value if isinstance(raw_value, str) else str(raw_value))
            if current_value is None:
                _send_menu(db, owner, max_client, settings, "Не удалось получить показания. Начните сдачу заново.")
                return
            previous = billing.previous_reading_for_meter(db, meter, payment.period)
            reading = MeterReading(
                payment_id=payment.id,
                meter_id=meter.id,
                previous_reading=previous,
                current_reading=current_value,
                is_manual=False,
            )
            submission.readings.append(reading)
        for other in payment.submissions:
            if other.id != submission.id and other.kind == SUB_KIND_SUBMISSION and other.is_current:
                other.is_current = False
        submission.is_current = True
        submission.status = SUB_RECEIVED
        submission.amount_declared = amount
        submission.submitted_at = utcnow()
        if submission.receipt_received_at is None:
            submission.receipt_received_at = submission.submitted_at
        if submission.meter_received_at is None:
            submission.meter_received_at = submission.submitted_at
        payment.manual_status = None
        payment.manual_amount = None
        db.flush()

    # Закрываем диалог до отправки результата.
    state.state = STATE_IDLE
    state.payment_id = None
    state.submission_id = None
    state.context = ""
    db.flush()

    updated = billing.recalc_payment(db, payment.id, recalc_subsequent=True)
    # Найти обновлённую версию в загруженном платеже.
    result_sub = next((s for s in updated.submissions if s.id == submission.id), submission)
    _send_submission_result(db, owner, updated, result_sub, max_client, settings)


def _cancel_flow(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    _cancel_drafts(db, owner)
    _reset_state(db, owner)
    _send_menu(db, owner, max_client, settings, "Сдача отменена.")


# ---------------------------------------------------------------------------
# Обработка входящих сообщений и callback-кнопок
# ---------------------------------------------------------------------------

def _parse_command(text: str) -> tuple[str | None, str]:
    text = (text or "").strip()
    if not text.startswith("/"):
        return None, ""
    parts = text.split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return command, arg


def _handle_message_created(
    db: Session,
    update: dict,
    max_client: MaxClient,
    settings: Settings,
    download_func,
) -> None:
    message = update.get("message") or {}
    sender = message.get("sender") or {}
    if sender.get("is_bot"):
        return
    recipient = message.get("recipient") or {}
    chat_type = recipient.get("chat_type")
    if chat_type and chat_type != "dialog":
        return
    user_id = sender.get("user_id")
    if not user_id:
        return
    body = message.get("body") or {}
    text = (body.get("text") or "").strip()
    command, arg = _parse_command(text)

    owner = find_owner_by_max_user_id(db, int(user_id))
    if owner is None:
        if command == "/start":
            _bind_and_greet(db, max_client, settings, sender, arg or None)
        elif command in ("/help", "/requisites", "/qr"):
            _send_raw(
                max_client,
                int(user_id),
                "Чтобы начать, откройте персональную ссылку-приглашение от администратора.",
            )
        else:
            _send_raw(max_client, int(user_id), INVITE_NEEDED_TEXT)
        return

    _touch_owner(db, owner)
    db.flush()

    if command in ("/start", "/menu"):
        _cancel_drafts(db, owner)
        _reset_state(db, owner)
        _send_menu(db, owner, max_client, settings)
        return
    if command == "/pay":
        _start_pay_flow(db, owner, max_client, settings)
        return
    if command == "/payments":
        if owner.is_admin:
            _send_admin_payments(db, owner, max_client, settings)
        else:
            _send_my_payments(db, owner, max_client, settings, 0)
        return
    if command in ("/requisites", "/qr"):
        _send_requisites(db, owner, max_client, settings)
        return
    if command == "/summary":
        _send_public_summary(db, owner, max_client, settings)
        return
    if command == "/help":
        _send_help(db, owner, max_client, settings)
        return
    if command == "/cancel":
        _cancel_flow(db, owner, max_client, settings)
        return

    state = _get_state(db, owner)
    refs = extract_attachment_refs(body.get("attachments"))

    if state.state in (STATE_AWAIT_RECEIPT, STATE_AWAIT_METER, STATE_AWAIT_READING, STATE_AWAIT_AMOUNT):
        if text.lower() in ("отмена", "cancel"):
            _cancel_flow(db, owner, max_client, settings)
            return
        payment = db.get(Payment, state.payment_id) if state.payment_id else None
        submission = db.get(Submission, state.submission_id) if state.submission_id else None
        if payment is None or submission is None or payment.owner_id != owner.id:
            _reset_state(db, owner)
            _send_menu(db, owner, max_client, settings, "Черновик сдачи не найден. Начните заново.")
            return

        if state.state in (STATE_AWAIT_RECEIPT, STATE_AWAIT_METER):
            if refs:
                _handle_file_upload(
                    db, owner, payment, submission, state, refs, max_client, settings, download_func
                )
                return
            if state.state == STATE_AWAIT_RECEIPT:
                hint = "Пришлите чек как фото или PDF либо нажмите «Отмена»."
            else:
                hint = "Пришлите фото показаний счётчика либо нажмите «Отмена»."
            _send_raw(max_client, owner.max_user_id, hint, [[cb_button("Отмена", "pay:cancel")]])
            return

        if state.state == STATE_AWAIT_READING:
            if refs:
                _send_raw(
                    max_client,
                    owner.max_user_id,
                    "Сейчас нужен не файл, а показание счётчика числом. Например: 6304 или 6304,5.",
                    [[cb_button("Отмена", "pay:cancel")]],
                )
                return
            if not text:
                _send_reading_prompt(db, owner, payment, state, max_client)
                return
            _handle_reading_input(db, owner, payment, submission, state, text, max_client, settings)
            return

        if state.state == STATE_AWAIT_AMOUNT:
            if refs:
                _send_raw(
                    max_client,
                    owner.max_user_id,
                    "Сейчас нужна сумма из чека числом, например 1596,25.",
                    [[cb_button("Отмена", "pay:cancel")]],
                )
                return
            if not text:
                _send_amount_prompt(db, owner, payment, state, max_client)
                return
            _handle_amount_input(db, owner, payment, submission, state, text, max_client, settings)
            return

    if refs:
        _send_menu(
            db,
            owner,
            max_client,
            settings,
            "Чтобы сдать чек и показания, нажмите «Сдать чек и показания».",
        )
        return

    if text and not command:
        _send_menu(db, owner, max_client, settings, "Выберите действие в меню.")
        return
    _send_menu(db, owner, max_client, settings)


def _handle_callback(
    db: Session,
    update: dict,
    max_client: MaxClient,
    settings: Settings,
    download_func,
) -> None:
    callback = update.get("callback") or {}
    user = callback.get("user") or {}
    user_id = user.get("user_id")
    payload = str(callback.get("payload") or "")
    callback_id = callback.get("callback_id")
    if callback_id:
        try:
            max_client.answer_callback(str(callback_id))
        except Exception as exc:  # noqa: BLE001
            logger.debug("answer_callback не отправлен: %s", exc)

    owner = find_owner_by_max_user_id(db, int(user_id) if user_id else None)
    if owner is None:
        if user_id:
            _send_raw(
                max_client,
                int(user_id),
                "Доступ не найден. Откройте персональную ссылку-приглашение от администратора.",
            )
        return
    _touch_owner(db, owner)
    db.flush()

    if payload == "menu:main":
        _send_menu(db, owner, max_client, settings)
    elif payload == "menu:pay":
        _start_pay_flow(db, owner, max_client, settings)
    elif payload == "menu:my_payments":
        _send_my_payments(db, owner, max_client, settings, 0)
    elif payload == "menu:requisites":
        _send_requisites(db, owner, max_client, settings)
    elif payload == "adm:readings_list":
        if owner.is_admin:
            _send_admin_readings_list(db, owner, max_client, settings)
        else:
            _send_menu(db, owner, max_client, settings)
    elif payload.startswith("adm:readings:"):
        if not owner.is_admin:
            _send_menu(db, owner, max_client, settings)
            return
        try:
            target_owner_id = int(payload.rsplit(":", 1)[1])
        except ValueError:
            _send_admin_readings_list(db, owner, max_client, settings)
            return
        _send_admin_owner_readings(db, owner, target_owner_id, max_client, settings)
    elif payload == "menu:admin_payments":
        if owner.is_admin:
            _send_admin_payments(db, owner, max_client, settings)
        else:
            _send_my_payments(db, owner, max_client, settings, 0)
    elif payload == "menu:summary":
        _send_public_summary(db, owner, max_client, settings)
    elif payload == "menu:help":
        _send_help(db, owner, max_client, settings)
    elif payload == "pay:cancel":
        _cancel_flow(db, owner, max_client, settings)
    elif payload.startswith("pay:period:"):
        try:
            payment_id = int(payload.rsplit(":", 1)[1])
        except ValueError:
            _send_menu(db, owner, max_client, settings)
            return
        _begin_payment(db, owner, payment_id, max_client, settings)
    elif payload.startswith("pay:extra:"):
        try:
            payment_id = int(payload.rsplit(":", 1)[1])
        except ValueError:
            _send_menu(db, owner, max_client, settings)
            return
        _begin_additional_payment(db, owner, payment_id, max_client, settings)
    elif payload.startswith("my:more:"):
        try:
            offset = max(0, int(payload.rsplit(":", 1)[1]))
        except ValueError:
            offset = 0
        _send_my_payments(db, owner, max_client, settings, offset)
    elif payload.startswith("adm:period:"):
        if not owner.is_admin:
            _send_my_payments(db, owner, max_client, settings, 0)
            return
        try:
            period_id = int(payload.rsplit(":", 1)[1])
        except ValueError:
            _send_admin_payments(db, owner, max_client, settings)
            return
        _send_admin_payments(db, owner, max_client, settings, period_id)
    else:
        _send_menu(db, owner, max_client, settings)


def _handle_bot_stopped(db: Session, update: dict) -> None:
    user = update.get("user") or {}
    owner = find_owner_by_max_user_id(db, int(user.get("user_id") or 0))
    if owner is not None:
        owner.dm_unavailable = True
        owner.dm_error = "Пользователь остановил бота или удалил диалог"
        db.flush()


def process_update(
    db: Session,
    update: dict,
    max_client: MaxClient | None,
    settings: Settings,
    download_func=None,
) -> None:
    """Обрабатывает одно событие MAX. Сессию коммитит вызывающая сторона."""
    update_type = update.get("update_type")
    if update_type in ("bot_stopped", "dialog_removed"):
        _handle_bot_stopped(db, update)
        return
    if max_client is None:
        logger.info("Пропущено событие %s: токен MAX не настроен", update_type)
        return
    if download_func is None:
        download_func = max_client.download_url

    if update_type == "bot_started":
        user = update.get("user") or {}
        _bind_and_greet(db, max_client, settings, user, update.get("payload"))
    elif update_type == "message_created":
        _handle_message_created(db, update, max_client, settings, download_func)
    elif update_type == "message_callback":
        _handle_callback(db, update, max_client, settings, download_func)
    else:
        logger.debug("Необработанный тип события MAX: %s", update_type)
