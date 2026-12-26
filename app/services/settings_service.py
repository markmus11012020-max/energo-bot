from __future__ import annotations

from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..constants import utcnow
from ..models import Setting

DEFAULT_TEMPLATES = {
    "tpl_general_5": (
        "Напоминаем: до {due_date} нужно оплатить электроэнергию за {payment_for} "
        "и отправить боту чек и фото показаний счётчика."
    ),
    "tpl_general_10": (
        "Напоминаем: до {due_date} осталось 5 дней, чтобы оплатить электроэнергию "
        "за {payment_for} и отправить боту чек и фото показаний счётчика."
    ),
    "tpl_debt": (
        "Здравствуйте, {name}!\n"
        "В учёте пока нет полных данных об оплате электроэнергии:\n"
        "{periods}\n\n"
        "Пожалуйста, отправьте чек и фото показаний счётчика."
    ),
    "tpl_rejected": (
        "Здравствуйте, {name}!\n"
        "Данные об оплате за {period_label} отклонены.\n"
        "Причина: {comment}\n\n"
        "Пожалуйста, отправьте чек и фото показаний заново."
    ),
    "tpl_received": (
        "✅ Данные за {period_label} получены. Спасибо! Администратор проверит оплату."
    ),
    "tpl_confirmed": (
        "✅ Оплата за {period_label} подтверждена.\n{details}"
    ),
    "tpl_underpaid": (
        "⚠️ По оплате за {period_label} обнаружена недоплата: {shortfall} ₽.\n"
        "{details}\n\n"
        "Проверьте показания и сумму чека. Можно доплатить или исправить данные."
    ),
    "tpl_review": (
        "⏳ Данные за {period_label} приняты и переданы администратору на проверку.\n{details}"
    ),
}

DEFAULT_SETTINGS: dict[str, str] = {
    "timezone": "Europe/Moscow",
    "reminder_time": "10:00",
    "general_days": "5,10",
    "debt_interval_days": "3",
    "due_day": "15",
    "open_day": "25",
    "first_period": "2027-01",
    "general_to_all": "0",
    "reminder_show_progress": "1",
    "admin_contact": "",
    # Тариф и МОП для новых периодов, а также порог резкого расхождения показаний.
    "default_tariff": "15.95",
    "default_mop": "400",
    "jump_ratio": "3",
    "jump_min_kwh": "100",
    # Реквизиты получателя и постоянного плательщика (редактируются в разделе «Реквизиты»).
    "req_recipient": 'Самарское отделение ПАО "Самараэнерго"',
    "req_inn": "6315222985",
    "req_kpp": "631645001",
    "req_account": "40702810454110106335",
    "req_bank": "ПОВОЛЖСКИЙ БАНК ПАО СБЕРБАНК",
    "req_bic": "043601607",
    "req_corr_account": "30101810200000000607",
    "req_contract": "20-8920Э",
    "req_payer_name": "Юренков Денис Викторович",
    "req_payer_address": (
        "Самарская обл., г. Самара, Железнодорожный район, ул. Тухачевского, д. 80, "
        "нежил помещение (офисы)"
    ),
    "req_meter_number": "35410868",
    # Служебные значения (заполняются приложением)
    "bot_username": "",
    "max_bot_user_id": "",
    "webhook_registered_at": "",
    "last_backup_at": "",
    "last_excel_import_at": "",
    "last_excel_import_summary": "",
    "initial_seed_done": "0",
    **DEFAULT_TEMPLATES,
}

# Поля, которые администратор может менять в настройках.
EDITABLE_SETTING_KEYS = [
    "timezone",
    "reminder_time",
    "general_days",
    "debt_interval_days",
    "due_day",
    "open_day",
    "first_period",
    "general_to_all",
    "reminder_show_progress",
    "admin_contact",
    "default_tariff",
    "default_mop",
    "jump_ratio",
    "jump_min_kwh",
    *DEFAULT_TEMPLATES.keys(),
]

TEMPLATE_HINTS = {
    "tpl_general_5": "Напоминание 5 числа. Доступно: {name}, {period_label}, {title}, {payment_for}, {due_date}.",
    "tpl_general_10": "Напоминание 10 числа. Доступно: {name}, {period_label}, {title}, {payment_for}, {due_date}.",
    "tpl_debt": "Напоминание о долге. Доступно: {name}, {periods} — список периодов, {period_label}, {due_date}.",
    "tpl_rejected": "Сообщение при отклонении. Доступно: {name}, {period_label}, {comment}.",
    "tpl_received": "Сообщение после получения данных. Доступно: {name}, {period_label}.",
    "tpl_confirmed": "Оплата подтверждена. Доступно: {name}, {period_label}, {details}, {charged}, {paid}, {consumption}, {reading}, {balance}.",
    "tpl_underpaid": "Недоплата (отправляется один раз за период). Доступно: {name}, {period_label}, {shortfall}, {details}, {charged}, {paid}, {consumption}, {reading}, {balance}.",
    "tpl_review": "Данные на проверке (подозрительное показание или исправление). Доступно: {name}, {period_label}, {details}.",
}

TIMEZONES = [
    "Europe/Kaliningrad",
    "Europe/Moscow",
    "Europe/Samara",
    "Asia/Yekaterinburg",
    "Asia/Omsk",
    "Asia/Novosibirsk",
    "Asia/Krasnoyarsk",
    "Asia/Irkutsk",
    "Asia/Yakutsk",
    "Asia/Vladivostok",
    "Asia/Magadan",
    "Asia/Kamchatka",
]


def ensure_default_settings(db: Session) -> None:
    existing = {row.key for row in db.scalars(select(Setting)).all()}
    for key, value in DEFAULT_SETTINGS.items():
        if key not in existing:
            db.add(Setting(key=key, value=value))
    db.flush()


def get_setting(db: Session, key: str, default: str | None = None) -> str:
    row = db.get(Setting, key)
    if row is not None:
        return row.value
    if key in DEFAULT_SETTINGS:
        return DEFAULT_SETTINGS[key]
    return "" if default is None else default


def get_bool_setting(db: Session, key: str, default: bool = False) -> bool:
    raw = get_setting(db, key, "1" if default else "0")
    return raw.strip().lower() in {"1", "true", "yes", "on", "да"}


def get_int_setting(db: Session, key: str, default: int) -> int:
    try:
        return int(get_setting(db, key, str(default)).strip())
    except (TypeError, ValueError):
        return default


def get_decimal_setting(db: Session, key: str, default: str) -> Decimal:
    try:
        return Decimal(get_setting(db, key, default).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return Decimal(default)


def get_float_setting(db: Session, key: str, default: float) -> float:
    try:
        return float(get_setting(db, key, str(default)).strip().replace(",", "."))
    except (TypeError, ValueError):
        return default


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value
        row.updated_at = utcnow()
    db.flush()


def get_all_settings(db: Session) -> dict[str, str]:
    data = dict(DEFAULT_SETTINGS)
    for row in db.scalars(select(Setting)).all():
        data[row.key] = row.value
    return data


def get_timezone(db: Session) -> ZoneInfo:
    name = get_setting(db, "timezone", "Europe/Moscow").strip() or "Europe/Moscow"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("Europe/Moscow")


def now_local(db: Session) -> datetime:
    return datetime.now(get_timezone(db))


def to_local_naive(db: Session, dt_utc_naive: datetime | None) -> datetime | None:
    """Переводит хранимую UTC-дату (naive) в локальное время из настроек."""
    if dt_utc_naive is None:
        return None
    return dt_utc_naive.replace(tzinfo=timezone.utc).astimezone(get_timezone(db)).replace(tzinfo=None)


def parse_reminder_time(db: Session) -> time:
    raw = get_setting(db, "reminder_time", "10:00").strip()
    try:
        hours, minutes = raw.split(":", 1)
        hour, minute = int(hours), int(minutes)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour=hour, minute=minute)
    except (ValueError, AttributeError):
        pass
    return time(hour=10, minute=0)


def get_general_days(db: Session) -> list[int]:
    raw = get_setting(db, "general_days", "5,10")
    days: list[int] = []
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        try:
            day = int(part)
        except ValueError:
            continue
        if 1 <= day <= 28 and day not in days:
            days.append(day)
    return sorted(days) or [5, 10]
