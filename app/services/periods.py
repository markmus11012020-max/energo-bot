from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
from typing import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..constants import PERIOD_STATUS_OPEN
from ..models import Owner, Payment, Period
from .settings_service import (
    ensure_default_settings,
    get_decimal_setting,
    get_int_setting,
    get_setting,
    now_local,
)

MONTHS_NOM = [
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
]
MONTHS_GEN = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]
MONTHS_PREP = [
    "январе",
    "феврале",
    "марте",
    "апреле",
    "мае",
    "июне",
    "июле",
    "августе",
    "сентябре",
    "октябре",
    "ноябре",
    "декабре",
]


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def parse_month_key(value: str) -> tuple[int, int]:
    parts = value.strip().split("-")
    if len(parts) != 2:
        raise ValueError("Ожидается формат YYYY-MM")
    year, month = int(parts[0]), int(parts[1])
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise ValueError("Некорректный месяц периода")
    return year, month


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def period_meta(year: int, month: int, due_day: int, open_day: int) -> dict:
    prev_year, prev_month = add_months(year, month, -1)
    max_day = calendar.monthrange(year, month)[1]
    prev_max_day = calendar.monthrange(prev_year, prev_month)[1]
    return {
        "code": month_key(year, month),
        "title": f"{MONTHS_NOM[month - 1]} {year}",
        "payment_for": f"{MONTHS_NOM[prev_month - 1].lower()} {prev_year}",
        "due_date": date(year, month, min(due_day, max_day)),
        "opens_at": date(prev_year, prev_month, min(open_day, prev_max_day)),
    }


def period_label(period: Period) -> str:
    return f"{period.title} (за {period.payment_for})"


def format_date_ru(value: date | None) -> str:
    if value is None:
        return ""
    return value.strftime("%d.%m.%Y")


def _iter_months(start: tuple[int, int], end: tuple[int, int]) -> Iterable[tuple[int, int]]:
    year, month = start
    while (year, month) <= end:
        yield year, month
        year, month = add_months(year, month, 1)


def create_period(db: Session, year: int, month: int) -> Period:
    """Создаёт период и строки оплат для всех действующих плательщиков."""
    due_day = max(1, min(28, get_int_setting(db, "due_day", 15)))
    open_day = max(1, min(28, get_int_setting(db, "open_day", 25)))
    meta = period_meta(year, month, due_day, open_day)
    existing = db.scalar(select(Period).where(Period.code == meta["code"]))
    if existing is not None:
        return existing
    period = Period(
        code=meta["code"],
        title=meta["title"],
        payment_for=meta["payment_for"],
        due_date=meta["due_date"],
        opens_at=meta["opens_at"],
        status=PERIOD_STATUS_OPEN,
        tariff=get_decimal_setting(db, "default_tariff", "15.95"),
        mop=get_decimal_setting(db, "default_mop", "400"),
    )
    db.add(period)
    db.flush()
    add_missing_payments_for_period(db, period)
    return period


def period_tariff(db: Session, period: Period) -> Decimal:
    if period.tariff is not None:
        return Decimal(period.tariff)
    return get_decimal_setting(db, "default_tariff", "15.95")


def period_mop(db: Session, period: Period) -> Decimal:
    if period.mop is not None:
        return Decimal(period.mop)
    return get_decimal_setting(db, "default_mop", "400")


def backfill_period_tariffs(db: Session) -> int:
    """Проставляет тариф и МОП уже созданным периодам, у которых они пустые."""
    tariff = get_decimal_setting(db, "default_tariff", "15.95")
    mop = get_decimal_setting(db, "default_mop", "400")
    updated = 0
    for period in db.scalars(select(Period)).all():
        if period.tariff is None:
            period.tariff = tariff
            updated += 1
        if period.mop is None:
            period.mop = mop
            updated += 1
    if updated:
        db.flush()
    return updated


def add_missing_payments_for_period(db: Session, period: Period) -> int:
    """Добавляет строки оплат для активных плательщиков, у которых их ещё нет."""
    payer_ids = db.scalars(select(Owner.id).where(Owner.is_payer.is_(True))).all()
    if not payer_ids:
        return 0
    existing_ids = set(
        db.scalars(select(Payment.owner_id).where(Payment.period_id == period.id)).all()
    )
    added = 0
    for owner_id in payer_ids:
        if owner_id in existing_ids:
            continue
        db.add(Payment(period_id=period.id, owner_id=owner_id))
        added += 1
    if added:
        db.flush()
    return added


def add_payments_for_owner(db: Session, owner: Owner, today: date | None = None) -> int:
    """При добавлении плательщика создаёт строки для актуальных и будущих периодов."""
    if not owner.is_payer:
        return 0
    today = today or now_local(db).date()
    threshold = date(today.year, today.month, 1)
    periods = db.scalars(
        select(Period).where(Period.due_date >= threshold).order_by(Period.due_date)
    ).all()
    existing = set(
        db.scalars(select(Payment.period_id).where(Payment.owner_id == owner.id)).all()
    )
    added = 0
    for period in periods:
        if period.id in existing:
            continue
        db.add(Payment(period_id=period.id, owner_id=owner.id))
        added += 1
    if added:
        db.flush()
    return added


def ensure_periods(db: Session, today: date | None = None) -> list[Period]:
    """Гарантирует наличие периодов от первого периода до следующего месяца включительно."""
    ensure_default_settings(db)
    backfill_period_tariffs(db)
    today = today or now_local(db).date()
    try:
        start = parse_month_key(get_setting(db, "first_period", "2027-01"))
    except ValueError:
        start = (2027, 1)
    current = (today.year, today.month)
    target = max(add_months(current[0], current[1], 1), start)
    created: list[Period] = []
    for year, month in _iter_months(start, target):
        code = month_key(year, month)
        existing = db.scalar(select(Period).where(Period.code == code))
        if existing is None:
            created.append(create_period(db, year, month))
        else:
            # Для уже существующих актуальных/будущих периодов дозаполняем строки новых плательщиков.
            if existing.due_date >= date(today.year, today.month, 1):
                add_missing_payments_for_period(db, existing)
    db.commit()
    return created


def all_periods(db: Session) -> list[Period]:
    return list(db.scalars(select(Period).order_by(Period.due_date.desc())).all())


def get_period_by_code(db: Session, code: str) -> Period | None:
    return db.scalar(select(Period).where(Period.code == code))


def current_due_period(db: Session, today: date | None = None) -> Period | None:
    """Период, срок оплаты которого приходится на текущий календарный месяц."""
    today = today or now_local(db).date()
    code = month_key(today.year, today.month)
    return db.scalar(select(Period).where(Period.code == code))


def pick_display_period(db: Session, today: date | None = None) -> Period | None:
    """Период для сводки по умолчанию: ближайший актуальный/просроченный/будущий."""
    today = today or now_local(db).date()
    periods = list(db.scalars(select(Period).order_by(Period.due_date)).all())
    if not periods:
        return None
    opened = [p for p in periods if p.opens_at <= today]
    upcoming = [p for p in opened if p.due_date >= today]
    if upcoming:
        return upcoming[0]
    overdue = [p for p in opened if p.due_date < today]
    if overdue:
        return overdue[-1]
    future = [p for p in periods if p.opens_at > today]
    return future[0] if future else periods[-1]


def next_period_to_open(db: Session, today: date | None = None) -> Period | None:
    today = today or now_local(db).date()
    return db.scalar(
        select(Period).where(Period.opens_at > today).order_by(Period.opens_at).limit(1)
    )


def period_is_editable_submissions(period: Period) -> bool:
    return period.status == PERIOD_STATUS_OPEN


def count_payments(db: Session, period_id: int) -> int:
    return int(db.scalar(select(func.count(Payment.id)).where(Payment.period_id == period_id)) or 0)
