from __future__ import annotations

from datetime import datetime, timezone

# Статусы оплаты
STATUS_PENDING = "pending"
STATUS_DATA_RECEIVED = "data_received"
STATUS_CONFIRMED = "confirmed"
STATUS_REJECTED = "rejected"
STATUS_EXEMPT = "exempt"

STATUS_LABELS = {
    STATUS_PENDING: "Не сдал",
    STATUS_DATA_RECEIVED: "Данные получены",
    STATUS_CONFIRMED: "Подтверждено",
    STATUS_REJECTED: "Отклонено",
    STATUS_EXEMPT: "Освобождён",
}
STATUS_BADGES = {
    STATUS_PENDING: "bad",
    STATUS_DATA_RECEIVED: "info",
    STATUS_CONFIRMED: "ok",
    STATUS_REJECTED: "warn",
    STATUS_EXEMPT: "muted",
}
# «Сдали» для целей напоминаний и общей сводки
SUBMITTED_STATUSES = {STATUS_DATA_RECEIVED, STATUS_CONFIRMED}
FINAL_STATUSES = {STATUS_DATA_RECEIVED, STATUS_CONFIRMED, STATUS_EXEMPT}
UNPAID_STATUSES = {STATUS_PENDING, STATUS_REJECTED}

# Статусы попыток сдачи
SUB_DRAFT = "draft"
SUB_RECEIVED = "received"
SUB_CONFIRMED = "confirmed"
SUB_REJECTED = "rejected"
SUB_CANCELLED = "cancelled"
SUB_LABELS = {
    SUB_DRAFT: "Черновик",
    SUB_RECEIVED: "На проверке",
    SUB_CONFIRMED: "Подтверждено",
    SUB_REJECTED: "Отклонено",
    SUB_CANCELLED: "Отменено",
}

# Состояния диалога
STATE_IDLE = "idle"
STATE_AWAIT_RECEIPT = "await_receipt"
STATE_AWAIT_METER = "await_meter"

KIND_GENERAL_5 = "general_5"
KIND_GENERAL_10 = "general_10"
KIND_DEBT = "debt"
KIND_REJECTED = "rejected"
KIND_RECEIVED = "received"
KIND_TEST = "test"
KIND_LABELS = {
    KIND_GENERAL_5: "Напоминание 5 числа",
    KIND_GENERAL_10: "Напоминание 10 числа",
    KIND_DEBT: "Напоминание о долге",
    KIND_REJECTED: "Отклонение данных",
    KIND_RECEIVED: "Данные получены",
    KIND_TEST: "Тестовое сообщение",
}

PERIOD_STATUS_OPEN = "open"
PERIOD_STATUS_CLOSED = "closed"
PERIOD_STATUS_LABELS = {PERIOD_STATUS_OPEN: "Открыт", PERIOD_STATUS_CLOSED: "Закрыт"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
