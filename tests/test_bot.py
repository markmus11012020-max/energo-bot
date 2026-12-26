from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.constants import (
    KIND_CONFIRMED,
    KIND_RECEIVED,
    KIND_REJECTED,
    KIND_UNDERPAID,
    STATE_AWAIT_AMOUNT,
    STATE_AWAIT_METER,
    STATE_AWAIT_READING,
    STATE_AWAIT_RECEIPT,
    STATE_IDLE,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_REJECTED,
    STATUS_UNDERPAID,
    SUB_CONFIRMED,
    SUB_DRAFT,
    SUB_KIND_ADDITIONAL,
    SUB_RECEIVED,
    SUB_REJECTED,
)
from app.db import new_session
from app.models import DialogState, MeterReading, NotificationLog, Owner, Payment, StoredFile, Submission
from app.services import admin_actions, billing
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


def submit_full(
    user_id: int,
    settings,
    fake: FakeMaxClient,
    *,
    reading: str = "1100",
    amount: str = "1995",
    receipt_url: str = "https://files.test/receipt",
    meter_url: str = "https://files.test/meter",
    start: bool = True,
) -> None:
    if start:
        run_update(callback(user_id, "menu:pay"), settings, fake)
    run_update(message_created(user_id, attachments=[image_attachment(receipt_url, 11)]), settings, fake)
    run_update(message_created(user_id, attachments=[image_attachment(meter_url, 12)]), settings, fake)
    assert "Шаг 3 из 4" in fake.messages[-1]["text"]
    run_update(message_created(user_id, text=reading), settings, fake)
    assert "Шаг 4 из 4" in fake.messages[-1]["text"]
    run_update(message_created(user_id, text=amount), settings, fake)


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
    assert "Сдать чек и показания" in buttons_text
    assert "Данные о платежах" in buttons_text and "Реквизиты" in buttons_text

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


def test_guided_submission_reading_amount_and_auto_confirm(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов Иван", "Петров Пётр"))
    period_id = data["period_id"]
    owner_id1 = data["owner_ids"][0]
    owner_id2 = data["owner_ids"][1]

    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay", "cb-pay-1"), settings, fake_max)
    assert "Шаг 1 из 4" in fake_max.messages[-1]["text"]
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
    assert "Чек получен" in fake_max.messages[-1]["text"] and "Шаг 2 из 4" in fake_max.messages[-1]["text"]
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

    # Фото показаний → запрос показания
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/meter", 12)]), settings, fake_max)
    assert "Шаг 3 из 4" in fake_max.messages[-1]["text"]
    assert "Предыдущее показание: 1000.00" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        state = db.get(DialogState, owner_id1)
        assert state.state == STATE_AWAIT_READING
    finally:
        db.close()

    # Нечисловой ввод показания не принимается.
    run_update(message_created(1001, text="потом"), settings, fake_max)
    assert "числом" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        assert db.get(DialogState, owner_id1).state == STATE_AWAIT_READING
    finally:
        db.close()

    # Показание 1100 → расход 100 кВт·ч, начисление 100×15,95+400 = 1995 ₽
    run_update(message_created(1001, text="1100"), settings, fake_max)
    assert "Шаг 4 из 4" in fake_max.messages[-1]["text"]
    assert "100.00 кВт·ч" in fake_max.messages[-1]["text"]
    assert "1 995 ₽" in fake_max.messages[-1]["text"]
    db = new_session()
    try:
        assert db.get(DialogState, owner_id1).state == STATE_AWAIT_AMOUNT
    finally:
        db.close()

    # Сумма из чека = 1995 → автоподтверждение
    run_update(message_created(1001, text="1995"), settings, fake_max)
    last_text = fake_max.messages[-1]["text"]
    assert "подтверждена" in last_text.lower()
    assert "100.00 кВт·ч" in last_text and "1 995 ₽" in last_text
    assert "Баланс: 0 ₽" in last_text

    payment = get_payment(owner_id1, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert payment.paid_total == Decimal("1995.00")
    assert payment.charge == Decimal("1995.00")
    assert payment.due_total == Decimal("1995.00")
    assert payment.consumption == Decimal("100.00")
    assert payment.balance_out == Decimal("0.00")
    sub = latest_submission(payment)
    assert sub.status == SUB_CONFIRMED
    assert sub.receipt is not None and sub.meter is not None
    assert sub.amount_declared == Decimal("1995.00")
    assert len(sub.readings) == 1
    assert sub.readings[0].previous_reading == Decimal("1000.00")
    assert sub.readings[0].current_reading == Decimal("1100.00")
    for file in (sub.receipt, sub.meter):
        path = settings.data_dir / "files" / file.stored_name
        assert path.exists() and path.stat().st_size == file.size > 0
    db = new_session()
    try:
        state = db.get(DialogState, owner_id1)
        assert state.state == STATE_IDLE and state.payment_id is None
        logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_CONFIRMED)).all()
        assert len(logs) == 1 and logs[0].status == "sent"
        assert summary_for_period(db, period_id).confirmed == 1
        assert summary_for_period(db, period_id).submitted == 1
    finally:
        db.close()

    # «Данные о платежах» собственника: показаны оплаченные кВт·ч и показание.
    run_update(callback(1001, "menu:my_payments", "cb-my-1"), settings, fake_max)
    text1 = fake_max.messages[-1]["text"]
    assert "Ваши платежи" in text1 and "Январь 2027 (за декабрь 2026) — подтверждено" in text1
    assert "оплачено 1 995 ₽" in text1 and "100.00 кВт·ч" in text1 and "показание 1100.00" in text1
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
    assert "Тариф: 15.95 ₽/кВт·ч · МОП: 400 ₽" in admin_text
    assert "Иванов Иван (кв. 1), 1 995 ₽, 100.00 кВт·ч — подтверждено" in admin_text
    assert "Петров Пётр (кв. 2) — не сдал" in admin_text


def test_two_files_in_one_message_and_pdf_receipt(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    period_id = data["period_id"]
    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:pay"), settings, fake_max)
    atts = [
        file_attachment("https://files.test/receipt.pdf", "receipt.pdf", 500),
        image_attachment("https://files.test/meter", 21),
    ]
    run_update(message_created(1001, attachments=atts), settings, fake_max)
    assert "Шаг 3 из 4" in fake_max.messages[-1]["text"]
    run_update(message_created(1001, text="1100"), settings, fake_max)
    run_update(message_created(1001, text="1995"), settings, fake_max)
    payment = get_payment(data["owner_ids"][0], period_id)
    assert payment.status == STATUS_CONFIRMED
    sub = latest_submission(payment)
    assert sub.receipt is not None and sub.receipt.mime == "application/pdf"
    assert sub.meter is not None and sub.meter.mime == "image/png"
    assert "подтверждена" in fake_max.messages[-1]["text"].lower()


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
    run_update(bot_started(1001), settings, fake_max)
    submit_full(1001, settings, fake_max)
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED

    db = new_session()
    try:
        ok, message = admin_actions.apply_payment_action(db, payment.id, "reject", "", "", settings, fake_max)
        assert not ok and "комментарий" in message.lower()
        assert get_payment(owner_id, period_id).status == STATUS_CONFIRMED
        ok, message = admin_actions.apply_payment_action(db, payment.id, "reject", "", "Не видно сумму чека", settings, fake_max)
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
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 3)]), settings, fake_max)
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/meter2", 4)]), settings, fake_max)
    assert "Шаг 3 из 4" in fake_max.messages[-1]["text"]
    run_update(message_created(1001, text="1100"), settings, fake_max)
    run_update(message_created(1001, text="1995"), settings, fake_max)
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert len(payment.submissions) == 2
    attempt2 = latest_submission(payment)
    assert attempt2.attempt_no == 2 and attempt2.status == SUB_CONFIRMED
    assert attempt2.is_current and payment.manual_status is None

    # Администратор подтверждает с суммой 1500.50 (меньше начисления, но ручное решение).
    db = new_session()
    try:
        ok, message = admin_actions.apply_payment_action(db, payment.id, "confirm", "1 500,50", "Проверено по чеку", settings, fake_max)
        assert ok and "подтверждена" in message.lower()
    finally:
        db.close()
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert payment.amount == Decimal("1500.50")
    assert payment.paid_total == Decimal("1500.50")
    assert payment.manual_status == STATUS_CONFIRMED
    assert latest_submission(payment).status == SUB_CONFIRMED
    assert payment.confirmed_at is not None


def test_multiple_periods_require_selection(settings, fake_max):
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
    assert "Шаг 1 из 4" in fake_max.messages[-1]["text"]
    run_update(callback(1001, "pay:cancel", "cb-cancel"), settings, fake_max)
    db = new_session()
    try:
        state = db.get(DialogState, data["owner_ids"][0])
        assert state.state == STATE_IDLE
        draft = db.scalar(select(Submission).where(Submission.status == SUB_DRAFT))
        assert draft is None
    finally:
        db.close()


def test_underpaid_notice_once_and_additional_payments_without_repeated_mop(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    owner_id = data["owner_ids"][0]
    period_id = data["period_id"]
    run_update(bot_started(1001), settings, fake_max)

    # Начисление 1995 ₽, чек на 1000 ₽ → недоплата 995 ₽ (допуск 19,95 ₽).
    submit_full(1001, settings, fake_max, reading="1100", amount="1000")
    last = fake_max.messages[-1]
    assert "недоплата" in last["text"].lower() and "995 ₽" in last["text"]
    payloads = [b["payload"] for row in last["buttons"] for b in row if b.get("type") == "callback"]
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_UNDERPAID
    assert payment.charge == Decimal("1995.00")
    assert payment.paid_total == Decimal("1000.00")
    assert payment.balance_out == Decimal("-995.00")
    assert f"pay:extra:{payment.id}" in payloads
    assert f"pay:period:{payment.id}" in payloads
    db = new_session()
    try:
        logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_UNDERPAID)).all()
        assert len(logs) == 1
        assert logs[0].dedup_key == f"underpaid:{payment.id}"
    finally:
        db.close()

    # Доплата 500 ₽: второй платёж внутри периода, МОП 400 ₽ повторно не начисляется.
    run_update(callback(1001, f"pay:extra:{payment.id}", "cb-extra-1"), settings, fake_max)
    assert "Доплата за декабрь 2026" in fake_max.messages[-1]["text"] and "Шаг 1 из 2" in fake_max.messages[-1]["text"]
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 31)]), settings, fake_max)
    # Приходят два сообщения: «Чек получен» и запрос суммы (Шаг 2 из 2).
    assert any("Шаг 2 из 2" in m["text"] and "сумму" in m["text"].lower() for m in fake_max.messages[-2:])
    run_update(message_created(1001, text="500"), settings, fake_max)
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_UNDERPAID
    assert payment.charge == Decimal("1995.00")  # МОП не удвоился
    assert payment.paid_total == Decimal("1500.00")
    assert payment.balance_out == Decimal("-495.00")
    assert len([s for s in payment.submissions if s.kind == SUB_KIND_ADDITIONAL]) == 1
    db = new_session()
    try:
        underpaid_logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_UNDERPAID)).all()
        assert len(underpaid_logs) == 1  # повторное сообщение о недоплате не отправлено
    finally:
        db.close()
    assert "Чек учтён" in fake_max.messages[-1]["text"]

    # Ещё доплата 495 ₽ → итого 1995 ₽, статус «Подтверждено», МОП по-прежнему один.
    run_update(callback(1001, f"pay:extra:{payment.id}", "cb-extra-2"), settings, fake_max)
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 32)]), settings, fake_max)
    run_update(message_created(1001, text="495"), settings, fake_max)
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert payment.charge == Decimal("1995.00")
    assert payment.paid_total == Decimal("1995.00")
    assert payment.balance_out == Decimal("0.00")
    assert len([s for s in payment.submissions if s.kind == SUB_KIND_ADDITIONAL]) == 2
    assert "подтверждена" in fake_max.messages[-1]["text"].lower()


def test_correction_resubmission_versions_go_to_admin_review(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    owner_id = data["owner_ids"][0]
    period_id = data["period_id"]
    run_update(bot_started(1001), settings, fake_max)
    submit_full(1001, settings, fake_max, reading="1100", amount="1995")
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    first_id = latest_submission(payment).id

    # Переподача: показание 1200, расход 200 кВт·ч, начисление 200×15,95+400 = 3590 ₽.
    run_update(callback(1001, "menu:pay", "cb-resubmit"), settings, fake_max)
    assert "Повторная сдача / исправление" in fake_max.messages[-1]["text"]
    assert "Исправление проверит администратор" in fake_max.messages[-1]["text"]
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/receipt", 41)]), settings, fake_max)
    run_update(message_created(1001, attachments=[image_attachment("https://files.test/meter2", 42)]), settings, fake_max)
    run_update(message_created(1001, text="1200"), settings, fake_max)
    run_update(message_created(1001, text="3590"), settings, fake_max)

    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_DATA_RECEIVED
    assert "провер" in fake_max.messages[-1]["text"].lower() or "администратор" in fake_max.messages[-1]["text"].lower()
    assert len(payment.submissions) == 2
    first = next(s for s in payment.submissions if s.id == first_id)
    new_sub = next(s for s in payment.submissions if s.id != first_id)
    assert first.status == SUB_CONFIRMED and not first.is_current  # старая версия сохранена
    assert new_sub.is_current and new_sub.is_correction and new_sub.status == SUB_RECEIVED
    assert new_sub.amount_declared == Decimal("3590.00")
    assert payment.charge == Decimal("3590.00")
    assert payment.consumption == Decimal("200.00")
    db = new_session()
    try:
        review_logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_RECEIVED)).all()
        assert len(review_logs) == 1
    finally:
        db.close()

    # Администратор проверяет исправление и подтверждает.
    db = new_session()
    try:
        ok, message = admin_actions.apply_payment_action(db, payment.id, "confirm", "", "Исправление проверено", settings, fake_max)
        assert ok, message
    finally:
        db.close()
    payment = get_payment(owner_id, period_id)
    assert payment.status == STATUS_CONFIRMED
    assert payment.manual_status == STATUS_CONFIRMED
    assert len(payment.submissions) == 2
    assert all(s.status == SUB_CONFIRMED for s in payment.submissions)
    assert next(s for s in payment.submissions if s.id == first_id).status == SUB_CONFIRMED


def test_low_reading_and_jump_go_to_review(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров", "Сидорова"))
    period_id = data["period_id"]
    owners = data["owner_ids"]
    run_update(bot_started(1001), settings, fake_max)
    submit_full(1001, settings, fake_max, reading="900", amount="1995")
    payment1 = get_payment(owners[0], period_id)
    assert payment1.status == STATUS_DATA_RECEIVED
    assert "ниже предыдущего" in payment1.review_reason

    # Резкий скачок: 100 → 1500 = 400 кВт·ч при обычных 100 кВт·ч (порог max(300, 200) = 300).
    run_update(bot_started(1002), settings, fake_max)
    submit_full(1002, settings, fake_max, reading="1500", amount="6780")
    payment2 = get_payment(owners[1], period_id)
    assert payment2.status == STATUS_DATA_RECEIVED
    assert "резко больше" in payment2.review_reason
    assert payment2.consumption == Decimal("500.00")

    # Обычное показание 1100 → подтверждено без проверки.
    run_update(bot_started(1003), settings, fake_max)
    submit_full(1003, settings, fake_max, reading="1100", amount="1995")
    payment3 = get_payment(owners[2], period_id)
    assert payment3.status == STATUS_CONFIRMED


def test_admin_last_readings_list_and_owner_detail(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров"))
    owner1, owner2 = data["owner_ids"]
    run_update(bot_started(1001), settings, fake_max)
    submit_full(1001, settings, fake_max, reading="1100", amount="1995")

    run_update(bot_started(9001), settings, fake_max)
    menu_buttons = str(fake_max.messages[-1]["buttons"])
    assert "adm:readings_list" in menu_buttons

    run_update(callback(9001, "adm:readings_list", "cb-readings-list"), settings, fake_max)
    last = fake_max.messages[-1]
    assert "Последние сданные показания (справочно)" in last["text"]
    assert "Иванов: 1100.00 (расход 100.00 кВт·ч" in last["text"]
    assert "Петров: база Excel: основной: 1000.00" in last["text"]
    payloads = [b["payload"] for row in last["buttons"] for b in row if b.get("type") == "callback"]
    assert f"adm:readings:{owner1}" in payloads and f"adm:readings:{owner2}" in payloads

    run_update(callback(9001, f"adm:readings:{owner1}", "cb-readings-owner"), settings, fake_max)
    detail = fake_max.messages[-1]
    assert "Последние сданные показания · Иванов" in detail["text"]
    assert "основной: 1000.00 → 1100.00 · расход 100.00 кВт·ч" in detail["text"]
    assert "Оплата: Подтверждено" in detail["text"]
    assert "начислено 1 995 ₽" in detail["text"]
    assert f"/admin/owners/{owner1}/readings" in str(detail["buttons"])

    run_update(callback(9001, f"adm:readings:{owner2}", "cb-readings-owner2"), settings, fake_max)
    detail2 = fake_max.messages[-1]
    assert "Сдач в боте ещё не было" in detail2["text"]
    assert "основной: 1000.00" in detail2["text"]

    # Обычный собственник не получает чужие показания по админскому callback.
    run_update(callback(1002, f"adm:readings:{owner1}", "cb-not-admin"), settings, fake_max)
    assert "Последние сданные показания · Иванов" not in fake_max.messages[-1]["text"]


def test_requisites_button_sends_text_and_permanent_qr(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов",))
    run_update(bot_started(1001), settings, fake_max)
    run_update(callback(1001, "menu:requisites", "cb-req"), settings, fake_max)
    last = fake_max.messages[-1]
    text = last["text"]
    assert "Самарское отделение ПАО" in text
    assert "631645001" in text
    assert "40702810454110106335" in text
    assert "20-8920Э" in text
    assert "Юренков Денис Викторович" in text
    assert "(офисы)" in text
    assert "35410868" in text
    assert last["image_url"] and last["image_url"].startswith("https://energo.test/qr.png?v=")
    buttons_text = str(last["buttons"])
    assert "/qr?v=" in buttons_text and "menu:main" in buttons_text

    # Команда /requisites работает так же.
    run_update(message_created(1001, text="/requisites"), settings, fake_max)
    assert "Реквизиты для оплаты электроэнергии" in fake_max.messages[-1]["text"]
    assert fake_max.messages[-1]["image_url"]
