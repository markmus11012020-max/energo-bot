from __future__ import annotations


from sqlalchemy import select

from app.constants import (
    KIND_RECEIVED,
    KIND_REJECTED,
    STATE_AWAIT_METER,
    STATE_AWAIT_RECEIPT,
    STATE_IDLE,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_REJECTED,
    SUB_CONFIRMED,
    SUB_DRAFT,
    SUB_RECEIVED,
    SUB_REJECTED,
)
from app.db import new_session
from app.models import DialogState, NotificationLog, Owner, Payment, StoredFile, Submission
from app.services import admin_actions
from app.services.bot import process_update
from app.services.payments import get_payment_full, latest_submission, summary_for_period
from conftest import FakeMaxClient, prepare_db


def bot_started(user_id: int, payload: str | None = None) -> dict:
    return {
        "update_type": "bot_started",
        "timestamp": 1,
        "chat_id": user_id,
        "user": {"user_id": user_id, "first_name": "Тест", "is_bot": False},
        "payload": payload,
    }


def message_created(user_id: int, text: str | None = None, attachments: list | None = None, mid: str = "m1") -> dict:
    return {
        "update_type": "message_created",
        "timestamp": 1,
        "message": {
            "sender": {"user_id": user_id, "first_name": "Тест", "is_bot": False},
            "recipient": {"chat_id": user_id, "chat_type": "dialog", "user_id": user_id},
            "timestamp": 1,
            "body": {"mid": mid, "seq": 1, "text": text, "attachments": attachments or []},
        },
    }


def callback(user_id: int, payload: str, callback_id: str = "cb-1") -> dict:
    return {
        "update_type": "message_callback",
        "timestamp": 1,
        "callback": {
            "callback_id": callback_id,
            "payload": payload,
            "user": {"user_id": user_id, "first_name": "Тест", "is_bot": False},
            "timestamp": 1,
        },
        "message": None,
    }


def image_attachment(url: str, photo_id: int = 1) -> dict:
    return {"type": "image", "payload": {"url": url, "photo_id": photo_id, "token": f"tok-{photo_id}"}}


def file_attachment(url: str, filename: str = "receipt.pdf", size: int = 1000) -> dict:
    return {"type": "file", "payload": {"url": url, "token": "tok-file"}, "filename": filename, "size": size}


def run_update(update: dict, settings, fake: FakeMaxClient):
    db = new_session()
    try:
        process_update(db, update, fake, settings)
        db.commit()
    finally:
        db.close()


def get_payment(owner_id: int, period_id: int) -> Payment:
    db = new_session()
    try:
        payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == period_id))
        assert payment is not None
        return get_payment_full(db, payment.id)
    finally:
        db.close()


def test_binding_by_invite_and_reuse_protection(settings, fake_max):
    data = prepare_db(
        settings,
        owners=("Иванов", "Петров"),
        link_owners=False,
        admin_user_id=None,
    )
    owner_id = data["owner_ids"][0]
    admin_owner_id = data["admin_owner_id"]

    run_update(bot_started(5555, "invite-token-1"), settings, fake_max)
    db = new_session()
    try:
        owner = db.get(Owner, owner_id)
        assert owner.max_user_id == 5555
        assert owner.linked_at is not None
    finally:
        db.close()
    assert "Регистрация завершена" in fake_max.messages[-1]["text"]
    buttons_text = str(fake_max.messages[-1]["buttons"])
    assert "Сдать чек и показания" in buttons_text and "Данные о платежах" in buttons_text

    # Чужой аккаунт по той же ссылке не привязывается.
    run_update(bot_started(6666, "invite-token-1"), settings, fake_max)
    assert "уже использована" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        owner = db.get(Owner, owner_id)
        assert owner.max_user_id == 5555
        assert db.scalar(select(Owner).where(Owner.max_user_id == 6666)) is None
    finally:
        db.close()

    # Неизвестный пользователь без ссылки получает пояснение.
    run_update(bot_started(7777), settings, fake_max)
    assert "персональную ссылку" in fake_max.messages[-1]["text"].lower()

    # Администратор привязывается по своей ссылке и получает админ-меню.
    run_update(bot_started(9001, "admin-invite-token"), settings, fake_max)
    db = new_session()
    try:
        admin = db.get(Owner, admin_owner_id)
        assert admin.max_user_id == 9001 and admin.is_admin and not admin.is_payer
    finally:
        db.close()
    assert "администратор" in fake_max.messages[-1]["text"].lower()
    assert "Открыть панель" in str(fake_max.messages[-1]["buttons"])


def test_guided_submission_with_two_messages(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов Иван", "Петров Пётр"))
    period_id = data["period_id"]
    owner_id1 = data["owner_ids"][0]
    owner_id2 = data["owner_ids"][1]

    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay", "cb-pay-1"), settings, fake_max)
    assert "Шаг 1 из 2" in fake_max.messages[-1]["text"]
    assert "Январь 2027" in fake_max.messages[-1]["text"]

    # Текст вместо файла не принимается, состояние остаётся прежним.
    run_update(message_created(1001, text="Сейчас отправлю"), settings, fake_max)
    assert "Пришлите чек" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        state = db.get(DialogState, owner_id1)
        assert state.state == STATE_AWAIT_RECEIPT
        assert db.scalar(select(Submission).where(Submission.payment_id == get_payment(owner_id1, period_id).id)) is not None
    finally:
        db.close()

    # Чек
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 11)]), settings, fake_max)
    assert "Чек получен" in fake_max.messages[-1]["text"] and "Шаг 2 из 2" in fake_max.messages[-1]["text"]
    payment = get_payment(owner_id1, period_id)
    assert payment.status == "pending"
    db = new_session()
    try:
        state = db.get(DialogState, owner_id1)
        assert state.state == STATE_AWAIT_METER
        files = list(db.scalars(select(StoredFile).where(StoredFile.payment_id == payment.id)).all())
        assert [f.kind for f in files] == ["receipt"]
        assert db.scalar(select(NotificationLog).where(NotificationLog.kind == KIND_RECEIVED)) is None
    finally:
        db.close()

    # Показания
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/meter", 12)]), settings, fake_max)
    assert "получены" in fake_max.messages[-1]["text"]
    assert "Январь 2027 (за декабрь 2026)" in fake_max.messages[-1]["text"]

    payment = get_payment(owner_id1, period_id)
    assert payment.status == STATUS_DATA_RECEIVED
    assert payment.last_submission_at is not None
    sub = latest_submission(payment)
    assert sub.status == SUB_RECEIVED
    assert sub.receipt is not None and sub.meter is not None
    assert sub.receipt.mime == "image/jpeg"
    assert sub.meter.mime == "image/png"
    for file in (sub.receipt, sub.meter):
        path = settings.data_dir / "files" / file.stored_name
        assert path.exists() and path.stat().st_size == file.size > 0
    db = new_session()
    try:
        state = db.get(DialogState, owner_id1)
        assert state.state == STATE_IDLE and state.payment_id is None
        logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_RECEIVED)).all()
        assert len(logs) == 1 and logs[0].status == "sent"
        assert db.get(Payment, payment.id).id == payment.id
        assert summary_for_period(db, period_id).submitted == 1
    finally:
        db.close()

    # Повторное нажатие «Сдать»: подходящих периодов больше нет.
    msg_count = len(fake_max.messages)
    run_update(callback(1001, "menu:pay", "cb-pay-2"), settings, fake_max)
    assert "нет открытых периодов" in fake_max.messages[-1]["text"].lower()
    assert len(fake_max.messages) == msg_count + 1

    # «Данные о платежах» собственника: только его запись.
    run_update(callback(1001, "menu:my_payments", "cb-my-1"), settings, fake_max)
    text1 = fake_max.messages[-1]["text"]
    assert "Ваши платежи" in text1 and "Январь 2027 (за декабрь 2026) — данные получены" in text1
    assert "Петров" not in text1

    # Второй собственник не видит чужую оплату и не получает админский экран.
    run_update(callback(1002, "menu:admin_payments", "cb-fake-admin"), settings, fake_max)
    text2 = fake_max.messages[-1]["text"]
    assert "Ваши платежи" in text2 and "Январь 2027 (за декабрь 2026) — не сдал" in text2
    assert "Иванов" not in text2

    # Общая сводка: только цифры, без имён.
    run_update(callback(1002, "menu:summary", "cb-summary"), settings, fake_max)
    summary_text = fake_max.messages[-1]["text"]
    assert "Сдали данные: 1 из 2" in summary_text
    assert "Иванов" not in summary_text and "Петров" not in summary_text

    # Админ видит всех.
    run_update(callback(9001, "menu:admin_payments", "cb-admin-all"), settings, fake_max)
    admin_text = fake_max.messages[-1]["text"]
    assert "Данные о платежах" in admin_text and "Сдали: 1 из 2" in admin_text
    assert "Иванов Иван" in admin_text and "Петров Пётр" in admin_text
    assert "Иванов Иван (кв. 1) — данные получены" in admin_text
    assert "Петров Пётр (кв. 2) — не сдал" in admin_text


def test_two_files_in_one_message_and_pdf_receipt(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    payment_id = get_payment(data["owner_ids"][0], data["period_id"]).id
    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay"), settings, fake_max)
    atts = [
        file_attachment("https://files.test/receipt.pdf", "receipt.pdf", 500),
        image_attachment("https://files.test/meter", 21),
    ]
    run_update(message_created(1001, attachments=atts), settings, fake_max)
    payment = get_payment(data["owner_ids"][0], data["period_id"])
    assert payment.status == STATUS_DATA_RECEIVED
    sub = latest_submission(payment)
    assert sub.receipt is not None and sub.receipt.mime == "application/pdf"
    assert sub.meter is not None and sub.meter.mime == "image/png"
    assert "получены" in fake_max.messages[-1]["text"]
    assert payment.id == payment_id


def test_invalid_download_keeps_state_and_reports(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    owner_id = data["owner_ids"][0]
    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay"), settings, fake_max)
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/unknown", 1)]), settings, fake_max)
    assert "Не удалось принять чек" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        state = db.get(DialogState, owner_id)
        assert state.state == STATE_AWAIT_RECEIPT
        assert db.scalar(select(StoredFile)) is None
    finally:
        db.close()
    # После ошибки можно успешно отправить файл.
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 2)]), settings, fake_max)
    assert "Чек получен" in fake_max.messages[-1]["text"]


def test_reject_then_resubmit_and_confirm(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров"))
    owner_id = data["owner_ids"][0]
    period_id = data["period_id"]
    # Первая сдача: чек + показания одним сообщением.
    run_update(callback(1001, "menu:pay"), settings, fake_max)
    run_update(
        message_created(
            1001,
            attachments=[image_attachment("https://files.test/receipt", 1), image_attachment("https://files.test/meter", 2)],
        ),
        settings,
        fake_max,
    )
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_DATA_RECEIVED

    db = new_session()
    try:
        ok, message = admin_actions.apply_payment_action(db, payment.id, "reject", "", "", settings, fake_max)
        assert not ok and "комментарий" in message.lower()
        # Без комментария статус не изменился.
        assert get_payment(owner_id, period_id).status == STATUS_DATA_RECEIVED

        ok, message = admin_actions.apply_payment_action(db, payment.id, "reject", "100", "Не видно сумму чека", settings, fake_max)
        assert ok and "отправлено" in message.lower()
    finally:
        db.close()

    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_REJECTED
    first_sub = latest_submission(payment)
    assert first_sub.status == SUB_REJECTED and first_sub.review_comment == "Не видно сумму чека"
    last_dm = fake_max.messages[-1]
    assert last_dm["user_id"] == 1001
    assert "отклонены" in last_dm["text"] and "Не видно сумму чека" in last_dm["text"]
    db = new_session()
    try:
        rejected_logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_REJECTED)).all()
        assert len(rejected_logs) == 1 and rejected_logs[0].status == "sent"
    finally:
        db.close()

    # Собственник сдаёт заново.
    run_update(callback(1001, "menu:pay", "cb-2"), settings, fake_max)
    assert "Предыдущая попытка отклонена" in fake_max.messages[-1]["text"]
    run_update(
        message_created(
            1001,
            attachments=[image_attachment("https://files.test/receipt", 3), image_attachment("https://files.test/meter2", 4)],
        ),
        settings,
        fake_max,
    )
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_DATA_RECEIVED
    assert payment.admin_comment == ""
    assert len(payment.submissions) == 2
    attempt2 = latest_submission(payment)
    assert attempt2.attempt_no == 2 and attempt2.status == SUB_RECEIVED

    # Администратор подтверждает и вносит сумму.
    db = new_session()
    try:
        ok, message = admin_actions.apply_payment_action(db, payment.id, "confirm", "1 500,50", "Проверено по чеку", settings, fake_max)
        assert ok and "подтверждена" in message.lower()
    finally:
        db.close()
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert str(payment.amount) == "1500.50"
    assert latest_submission(payment).status == SUB_CONFIRMED
    assert payment.confirmed_at is not None


def test_multiple_periods_require_selection(settings, fake_max):
    from datetime import date

    data = prepare_db(
        settings,
        owners=("Иванов",),
        extra_period={
            "code": "2027-02",
            "title": "Февраль 2027",
            "payment_for": "январь 2027",
            "opens_at": date(2026, 12, 1),
            "due_date": date(2027, 2, 15),
        },
    )
    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay"), settings, fake_max)
    last = fake_max.messages[-1]
    assert "Выберите период" in last["text"]
    payloads = [b["payload"] for row in last["buttons"] for b in row if b.get("type") == "callback"]
    assert "pay:period:" in " ".join(payloads)
    assert "pay:cancel" in payloads
    db = new_session()
    try:
        feb_payment = db.scalar(select(Payment).where(Payment.period_id == data["extra_period_id"]))
        feb_payload = f"pay:period:{feb_payment.id}"
    finally:
        db.close()
    assert feb_payload in payloads
    run_update(callback(1001, feb_payload, "cb-feb"), settings, fake_max)
    assert "Февраль 2027" in fake_max.messages[-1]["text"] and "январь 2027" in fake_max.messages[-1]["text"]
    run_update(callback(1001, "pay:cancel", "cb-cancel"), settings, fake_max)
    db = new_session()
    try:
        state = db.get(DialogState, data["owner_ids"][0])
        assert state.state == STATE_IDLE
        draft = db.scalar(select(Submission).where(Submission.status == SUB_DRAFT))
        assert draft is None  # черновик отменён
    finally:
        db.close()
