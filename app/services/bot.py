from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import (
    KIND_RECEIVED,
    PERIOD_STATUS_OPEN,
    STATE_AWAIT_METER,
    STATE_AWAIT_RECEIPT,
    STATE_IDLE,
    STATUS_DATA_RECEIVED,
    STATUS_REJECTED,
    SUB_CANCELLED,
    SUB_DRAFT,
    SUB_RECEIVED,
    UNPAID_STATUSES,
    utcnow,
)
from ..models import DialogState, Owner, Payment, Period, Submission
from . import payments as payments_service
from .files import (
    AttachmentRef,
    FileValidationError,
    extract_attachment_refs,
    save_submission_file,
)
from .invites import find_owner_by_invite_token, find_owner_by_max_user_id
from .max_client import MaxApiError, MaxClient, cb_button, link_button
from .notifications import send_dm
from .periods import (
    format_date_ru,
    next_period_to_open,
    period_label,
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

def _send_raw(max_client: MaxClient, user_id: int | None, text: str, buttons=None) -> None:
    if not user_id:
        return
    try:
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
        state = DialogState(owner_id=owner.id, state=STATE_IDLE)
        db.add(state)
        db.flush()
    return state


def _reset_state(db: Session, owner: Owner) -> None:
    state = _get_state(db, owner)
    state.state = STATE_IDLE
    state.payment_id = None
    state.submission_id = None
    db.flush()


def _cancel_drafts(db: Session, owner: Owner, except_payment_id: int | None = None) -> None:
    drafts = db.scalars(
        select(Submission)
        .join(Submission.payment)
        .where(Payment.owner_id == owner.id, Submission.status == SUB_DRAFT)
    ).all()
    for draft in drafts:
        if except_payment_id is not None and draft.payment_id == except_payment_id:
            continue
        draft.status = SUB_CANCELLED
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


# ---------------------------------------------------------------------------
# Меню и статические разделы
# ---------------------------------------------------------------------------

def _panel_url(settings: Settings) -> str:
    return f"{settings.normalized_base_url}/admin"


def _menu_buttons(owner: Owner, settings: Settings) -> list[list[dict]]:
    rows: list[list[dict]] = []
    if owner.is_payer:
        rows.append([cb_button("Сдать чек и показания", "menu:pay")])
    payments_payload = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    rows.append(
        [
            cb_button("Данные о платежах", payments_payload),
            cb_button("Общая сводка", "menu:summary"),
        ]
    )
    last_row = [cb_button("Помощь", "menu:help")]
    if owner.is_admin:
        last_row.append(link_button("Открыть панель", _panel_url(settings)))
    rows.append(last_row)
    return rows


def _menu_text(owner: Owner) -> str:
    lines = [f"Здравствуйте, {owner.full_name}!"]
    if owner.is_payer:
        lines.append(
            "Это бот учёта оплаты электроэнергии. Здесь можно сдать чек и фото показаний, "
            "посмотреть свои платежи и общую сводку по дому."
        )
    else:
        lines.append("Это бот учёта оплаты электроэнергии.")
    if owner.is_admin:
        lines.append("Вам доступен просмотр данных о платежах всех собственников.")
    lines.append("")
    lines.append("Выберите действие:")
    return "\n".join(lines)


def _send_menu(db: Session, owner: Owner, max_client: MaxClient, settings: Settings, prefix: str = "") -> None:
    text = (prefix + "\n\n" if prefix else "") + _menu_text(owner)
    _send_raw(max_client, owner.max_user_id, text, _menu_buttons(owner, settings))


def _help_text(db: Session, owner: Owner, settings: Settings) -> str:
    lines = [
        "Как сдать данные:",
        "1. Нажмите «Сдать чек и показания».",
        "2. Выберите период оплаты.",
        "3. Пришлите чек (фото или PDF).",
        "4. Пришлите фото показаний счётчика.",
        "",
        "Напоминания приходят 5 и 10 числа, после 15 числа — каждые 3 дня, "
        "пока данные не будут сданы.",
        "Сумму оплаты можно уточнить у администратора.",
    ]
    contact = get_setting(db, "admin_contact", "").strip()
    if contact:
        lines.extend(["", f"Связь с администратором: {contact}"])
    if owner.is_admin:
        lines.extend(["", f"Панель администратора: {_panel_url(settings)}"])
    return "\n".join(lines)


def _send_help(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    rows = [[cb_button("В меню", "menu:main")]]
    if owner.is_admin:
        rows[0].append(link_button("Открыть панель", _panel_url(settings)))
    _send_raw(max_client, owner.max_user_id, _help_text(db, owner, settings), rows)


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
    lines = ["Ваши платежи:", ""]
    for payment in chunk:
        submitted_local = None
        submission = payments_service.latest_submission(payment)
        if submission is not None and submission.submitted_at is not None:
            submitted_local = to_local_naive(db, submission.submitted_at)
        elif payment.last_submission_at is not None:
            submitted_local = to_local_naive(db, payment.last_submission_at)
        lines.append(payments_service.owner_payment_line(payment, submitted_local))
    if not chunk:
        lines.append("Записей на этой странице нет.")
    rows: list[list[dict]] = []
    if offset + PAGE_SIZE_MY_PAYMENTS < len(all_payments):
        rows.append([cb_button("Показать ещё", f"my:more:{offset + PAGE_SIZE_MY_PAYMENTS}")])
    bottom: list[dict] = []
    if owner.is_payer:
        bottom.append(cb_button("Сдать чек и показания", "menu:pay"))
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
    text = payments_service.admin_summary_text(period, summary, payments, today)
    rows: list[list[dict]] = []
    periods = list(db.scalars(select(Period).order_by(Period.due_date.desc()).limit(MAX_ADMIN_PERIOD_BUTTONS)).all())
    # Показываем кнопки выбора периода (по две в ряд).
    period_buttons = [
        cb_button(
            f"{p.title}{' (закрыт)' if p.status != PERIOD_STATUS_OPEN else ''}",
            f"adm:period:{p.id}",
        )
        for p in periods
    ]
    for idx in range(0, len(period_buttons), 2):
        rows.append(period_buttons[idx : idx + 2])
    rows.append([link_button("Открыть панель", _panel_url(settings)), cb_button("В меню", "menu:main")])
    _send_raw(max_client, owner.max_user_id, text, rows)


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
# Сдача чека и показаний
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
        or payment.status not in UNPAID_STATUSES
    ):
        _send_menu(db, owner, max_client, settings, "Этот период сейчас недоступен для сдачи.")
        return

    _cancel_drafts(db, owner, except_payment_id=payment.id)
    draft = _draft_for_payment(db, payment.id)
    if draft is None:
        draft = Submission(payment_id=payment.id, attempt_no=_next_attempt_no(db, payment.id), status=SUB_DRAFT)
        db.add(draft)
        db.flush()

    has_receipt = _file_exists(db, draft.id, "receipt")
    has_meter = _file_exists(db, draft.id, "meter")
    if has_receipt and has_meter:
        # Аномальный черновик с обоими файлами — доводим до «получено».
        _finalize_submission(db, owner, payment, draft, _get_state(db, owner), max_client, settings)
        return

    state = _get_state(db, owner)
    state.payment_id = payment.id
    state.submission_id = draft.id
    state.state = STATE_AWAIT_METER if has_receipt else STATE_AWAIT_RECEIPT
    db.flush()

    lines: list[str] = []
    if payment.status == STATUS_REJECTED and (payment.admin_comment or "").strip():
        lines.append("Предыдущая попытка отклонена: " + payment.admin_comment.strip())
        lines.append("")
    lines.append(f"Оплата за {payment.period.payment_for} — {payment.period.title}.")
    lines.append(f"Срок оплаты: до {format_date_ru(payment.period.due_date)}.")
    lines.append("")
    if state.state == STATE_AWAIT_METER:
        lines.append("Чек уже получен. Шаг 2 из 2: пришлите фото показаний счётчика.")
    else:
        lines.append("Шаг 1 из 2: пришлите чек (фото или PDF).")
        lines.append("После чека бот попросит фото показаний счётчика.")
    _send_raw(
        max_client,
        owner.max_user_id,
        "\n".join(lines),
        [[cb_button("Отмена", "pay:cancel")]],
    )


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
        if payments_service.draft_partial_status(payment) == "receipt_only":
            label += " — продолжить"
        elif payment.status == STATUS_REJECTED:
            label += " — сдать заново"
        buttons.append([cb_button(label, f"pay:period:{payment.id}")])
    buttons.append([cb_button("Отмена", "pay:cancel")])
    _send_raw(
        max_client,
        owner.max_user_id,
        "Выберите период, за который хотите сдать чек и показания:",
        buttons,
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

        # Если в том же сообщении пришло два файла — второй пробуем принять как показания.
        if len(refs) >= 2:
            try:
                meter_data = _fetch_attachment(download_func, refs[1])
                save_submission_file(
                    db,
                    settings,
                    owner=owner,
                    payment=payment,
                    submission=submission,
                    kind="meter",
                    data=meter_data,
                    original_name=refs[1].filename,
                )
                submission.meter_received_at = utcnow()
                _finalize_submission(db, owner, payment, submission, state, max_client, settings)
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
                    "Шаг 2 из 2: пришлите фото показаний счётчика.",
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
            "Чек получен ✅\nШаг 2 из 2: пришлите фото показаний счётчика.",
            [[cb_button("Отмена", "pay:cancel")]],
        )
        return

    if state.state == STATE_AWAIT_METER:
        try:
            data = _fetch_attachment(download_func, refs[0])
            save_submission_file(
                db,
                settings,
                owner=owner,
                payment=payment,
                submission=submission,
                kind="meter",
                data=data,
                original_name=refs[0].filename,
            )
        except FileValidationError as exc:
            _send_raw(
                max_client,
                owner.max_user_id,
                f"Не удалось принять фото показаний: {exc}.\n"
                "Пришлите фото показаний счётчика ещё раз.",
                [[cb_button("Отмена", "pay:cancel")]],
            )
            return
        submission.meter_received_at = utcnow()
        _finalize_submission(db, owner, payment, submission, state, max_client, settings)


def _finalize_submission(
    db: Session,
    owner: Owner,
    payment: Payment,
    submission: Submission,
    state: DialogState,
    max_client: MaxClient,
    settings: Settings,
) -> None:
    now = utcnow()
    submission.status = SUB_RECEIVED
    submission.submitted_at = now
    payment.status = STATUS_DATA_RECEIVED
    payment.last_submission_at = now
    payment.admin_comment = ""
    payment.confirmed_at = None
    state.state = STATE_IDLE
    state.payment_id = None
    state.submission_id = None
    db.flush()

    text = render_template(
        get_setting(db, "tpl_received"),
        {
            "name": owner.full_name,
            "period_label": period_label(payment.period),
            "title": payment.period.title,
            "payment_for": payment.period.payment_for,
            "due_date": format_date_ru(payment.period.due_date),
        },
    )
    payments_kind = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    buttons = [
        [cb_button("Данные о платежах", payments_kind), cb_button("В меню", "menu:main")],
    ]
    send_dm(
        db,
        max_client,
        owner,
        text,
        KIND_RECEIVED,
        buttons=buttons,
        payment=payment,
        period=payment.period,
    )


def _cancel_flow(db: Session, owner: Owner, max_client: MaxClient, settings: Settings) -> None:
    _cancel_drafts(db, owner)
    _reset_state(db, owner)
    db.flush()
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
        elif command == "/help":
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

    if state.state in (STATE_AWAIT_RECEIPT, STATE_AWAIT_METER):
        if text.lower() in ("отмена", "cancel"):
            _cancel_flow(db, owner, max_client, settings)
            return
        payment = db.get(Payment, state.payment_id) if state.payment_id else None
        submission = db.get(Submission, state.submission_id) if state.submission_id else None
        if payment is None or submission is None or payment.owner_id != owner.id:
            _reset_state(db, owner)
            _send_menu(db, owner, max_client, settings, "Черновик сдачи не найден. Начните заново.")
            return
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
