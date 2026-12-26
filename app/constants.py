from __future__ import annotations

from datetime import datetime, timezone

# Статусы оплаты
STATUS_PENDING = "pending"
STATUS_DATA_RECEIVED = "data_received"  # «На проверке» у администратора
STATUS_CONFIRMED = "confirmed"
STATUS_UNDERPAID = "underpaid"
STATUS_REJECTED = "rejected"
STATUS_EXEMPT = "exempt"

STATUS_LABELS = {
    STATUS_PENDING: "Не сдал",
    STATUS_DATA_RECEIVED: "На проверке",
    STATUS_CONFIRMED: "Подтверждено",
    STATUS_UNDERPAID: "Недоплата",
    STATUS_REJECTED: "Отклонено",
    STATUS_EXEMPT: "Освобождён",
}
STATUS_BADGES = {
    STATUS_PENDING: "bad",
    STATUS_DATA_RECEIVED: "info",
    STATUS_CONFIRMED: "ok",
    STATUS_UNDERPAID: "warn",
    STATUS_REJECTED: "bad",
    STATUS_EXEMPT: "muted",
}
# «Сдали» для целей напоминаний и общей сводки
SUBMITTED_STATUSES = {STATUS_DATA_RECEIVED, STATUS_CONFIRMED, STATUS_UNDERPAID}
# Финальные статусы: напоминания (общие, о долге, о недоплате) больше не отправляются
FINAL_STATUSES = {STATUS_DATA_RECEIVED, STATUS_CONFIRMED, STATUS_UNDERPAID, STATUS_EXEMPT}
UNPAID_STATUSES = {STATUS_PENDING, STATUS_REJECTED}
# Статусы, при которых оплата считается подтверждённой (для «последнего оплаченного показания»)
PAID_STATUSES = {STATUS_CONFIRMED}

# Статусы попыток сдачи
SUB_DRAFT = "draft"
SUB_RECEIVED = "received"
SUB_CONFIRMED = "confirmed"
SUB_UNDERPAID = "underpaid"
SUB_REJECTED = "rejected"
SUB_CANCELLED = "cancelled"
SUB_ARCHIVED = "archived"
SUB_LABELS = {
    SUB_DRAFT: "Черновик",
    SUB_RECEIVED: "На проверке",
    SUB_CONFIRMED: "Подтверждено",
    SUB_UNDERPAID: "Недоплата",
    SUB_REJECTED: "Отклонено",
    SUB_CANCELLED: "Отменено",
    SUB_ARCHIVED: "Снято администратором",
}

# Виды попыток
SUB_KIND_SUBMISSION = "submission"  # чек + фото счётчика + показания + сумма
SUB_KIND_ADDITIONAL = "additional_payment"  # доплата: чек + сумма, без нового показания

# Состояния диалога
STATE_IDLE = "idle"
STATE_AWAIT_RECEIPT = "await_receipt"
STATE_AWAIT_METER = "await_meter"
STATE_AWAIT_READING = "await_reading"
STATE_AWAIT_AMOUNT = "await_amount"

KIND_GENERAL_5 = "general_5"
KIND_GENERAL_10 = "general_10"
KIND_DEBT = "debt"
KIND_REJECTED = "rejected"
KIND_RECEIVED = "received"
KIND_CONFIRMED = "confirmed"
KIND_UNDERPAID = "underpaid"
KIND_PAYMENT_ACK = "payment_ack"
KIND_TEST = "test"
KIND_LABELS = {
    KIND_GENERAL_5: "Напоминание 5 числа",
    KIND_GENERAL_10: "Напоминание 10 числа",
    KIND_DEBT: "Напоминание о долге",
    KIND_REJECTED: "Отклонение данных",
    KIND_RECEIVED: "Данные получены (на проверке)",
    KIND_CONFIRMED: "Оплата подтверждена",
    KIND_UNDERPAID: "Недоплата",
    KIND_PAYMENT_ACK: "Платёж учтён",
    KIND_TEST: "Тестовое сообщение",
}

PERIOD_STATUS_OPEN = "open"
PERIOD_STATUS_CLOSED = "closed"
PERIOD_STATUS_LABELS = {PERIOD_STATUS_OPEN: "Открыт", PERIOD_STATUS_CLOSED: "Закрыт"}

# Типы вложений MAX
SUB_KIND_LABELS = {
    SUB_KIND_SUBMISSION: "Чек и показания",
    SUB_KIND_ADDITIONAL: "Доплата по чеку",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
