"""Пересчёт платежей и проверка показаний.

Ядро расчёта сумм находится в calc.py; здесь — связь с БД, версиями и балансами.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..constants import (
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_EXEMPT,
    STATUS_PENDING,
    STATUS_REJECTED,
    STATUS_UNDERPAID,
    SUB_ARCHIVED,
    SUB_CANCELLED,
    SUB_CONFIRMED,
    SUB_DRAFT,
    SUB_KIND_ADDITIONAL,
    SUB_KIND_SUBMISSION,
    SUB_LABELS,
    SUB_RECEIVED,
    SUB_REJECTED,
    SUB_UNDERPAID,
    utcnow,
)
from ..models import Meter, MeterReading, Owner, Payment, Period, Submission
from . import calc
from .periods import period_mop, period_tariff
from .settings_service import get_float_setting, to_local_naive

ZERO = Decimal("0.00")


def _payment_eager():
    return (
        joinedload(Payment.owner),
        joinedload(Payment.period),
        selectinload(Payment.submissions).selectinload(Submission.readings).selectinload(MeterReading.meter),
        selectinload(Payment.submissions).selectinload(Submission.files),
    )


def load_payment(db: Session, payment_id: int) -> Payment | None:
    return db.scalar(
        select(Payment)
        .where(Payment.id == payment_id)
        .options(*_payment_eager())
        .execution_options(populate_existing=True)
    )


def load_owner_payments(db: Session, owner_id: int) -> list[Payment]:
    return list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .where(Payment.owner_id == owner_id)
            .options(*_payment_eager())
            .execution_options(populate_existing=True)
            .order_by(Period.code)
        )
        .unique()
        .all()
    )


def current_full_submission(payment: Payment) -> Submission | None:
    candidates = [
        s
        for s in payment.submissions
        if s.kind == SUB_KIND_SUBMISSION
        and s.is_current
        and s.status not in (SUB_DRAFT, SUB_CANCELLED, SUB_ARCHIVED, SUB_REJECTED)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda s: s.attempt_no)


def credited_submissions(payment: Payment) -> list[Submission]:
    """Версии, суммы которых учитываются как оплата за период."""
    result: list[Submission] = []
    current = current_full_submission(payment)
    if current is not None and current.amount_declared is not None:
        result.append(current)
    for sub in payment.submissions:
        if sub.kind != SUB_KIND_ADDITIONAL:
            continue
        if sub.status in (SUB_DRAFT, SUB_CANCELLED, SUB_ARCHIVED, SUB_REJECTED):
            continue
        if sub.amount_declared is not None:
            result.append(sub)
    return result


def calculate_paid_total(payment: Payment) -> Decimal:
    credited = credited_submissions(payment)
    if credited:
        return calc.q2(sum((Decimal(s.amount_declared or 0) for s in credited), Decimal("0")))
    if payment.manual_amount is not None:
        return calc.q2(payment.manual_amount)
    return ZERO


def readings_by_submission(submission: Submission | None) -> list[MeterReading]:
    if submission is None:
        return []
    return sorted(submission.readings, key=lambda r: (r.meter.sort_order if r.meter else 0, r.id or 0))


def _active_meters(db: Session, owner_id: int) -> list[Meter]:
    return list(
        db.scalars(
            select(Meter)
            .where(Meter.owner_id == owner_id, Meter.is_active.is_(True))
            .order_by(Meter.sort_order, Meter.id)
        ).all()
    )


def _prior_payments(db: Session, owner_id: int, period_code: str) -> list[Payment]:
    return list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .where(Payment.owner_id == owner_id, Period.code < period_code)
            .options(joinedload(Payment.period))
            .order_by(Period.code)
        )
        .unique()
        .all()
    )


def previous_reading_for_meter(
    db: Session, meter: Meter, period: Period, *, before_code: str | None = None
) -> Decimal | None:
    """Предыдущее принятое показание для счётчика: из прошлых периодов или базовое из Excel."""
    code = before_code or period.code
    rows = db.execute(
        select(MeterReading.current_reading, Submission.attempt_no)
        .join(Submission, MeterReading.submission_id == Submission.id)
        .join(Payment, Submission.payment_id == Payment.id)
        .join(Period, Payment.period_id == Period.id)
        .where(
            MeterReading.meter_id == meter.id,
            Period.code < code,
            Submission.kind == SUB_KIND_SUBMISSION,
            Submission.is_current.is_(True),
            Submission.status.notin_([SUB_DRAFT, SUB_CANCELLED, SUB_ARCHIVED, SUB_REJECTED]),
            MeterReading.current_reading.is_not(None),
        )
        .order_by(Period.code.desc(), Submission.attempt_no.desc())
    ).all()
    if rows:
        return calc.q2(rows[0][0])
    if meter.base_reading is not None:
        return calc.q2(meter.base_reading)
    return None


def baseline_consumption_for_meter(
    db: Session, meter: Meter, period: Period, *, exclude_submission_id: int | None = None
) -> Decimal | None:
    """Обычный расход для проверки резкого скачка: среднее последних до 3 периодов или база из Excel."""
    rows = db.execute(
        select(MeterReading.consumption)
        .join(Submission, MeterReading.submission_id == Submission.id)
        .join(Payment, Submission.payment_id == Payment.id)
        .join(Period, Payment.period_id == Period.id)
        .where(
            MeterReading.meter_id == meter.id,
            Period.code < period.code,
            Submission.kind == SUB_KIND_SUBMISSION,
            Submission.is_current.is_(True),
            Submission.status.notin_([SUB_DRAFT, SUB_CANCELLED, SUB_ARCHIVED, SUB_REJECTED]),
            MeterReading.consumption.is_not(None),
            MeterReading.check_result.in_(["ok", "jump", "admin"]),
        )
        .order_by(Period.code.desc())
        .limit(3)
    ).all()
    values = [calc.q2(v[0]) for v in rows if v[0] is not None and v[0] >= 0]
    if values:
        return calc.q2(sum(values) / len(values))
    if meter.base_consumption is not None:
        return calc.q2(meter.base_consumption)
    return None


def evaluate_readings(
    db: Session, payment: Payment, submission: Submission, *, refresh_previous: bool = True
) -> tuple[bool, list[str], list[Decimal]]:
    """Проверяет показания версии. Возвращает (есть ли проблемы, причины, расходы по счётчикам)."""
    jump_ratio = Decimal(str(get_float_setting(db, "jump_ratio", 3.0)))
    jump_min_kwh = Decimal(str(get_float_setting(db, "jump_min_kwh", 100.0)))
    issues: list[str] = []
    consumptions: list[Decimal] = []
    active_meters = _active_meters(db, payment.owner_id)
    readings = sorted(submission.readings, key=lambda r: r.id or 0)

    by_meter = {r.meter_id: r for r in readings}
    if active_meters and not readings:
        issues.append("Не введены показания счётчиков")

    for reading in readings:
        meter = reading.meter
        if meter is None:
            meter = db.get(Meter, reading.meter_id)
        if refresh_previous and meter is not None:
            reading.previous_reading = previous_reading_for_meter(db, meter, payment.period)
        baseline = (
            baseline_consumption_for_meter(db, meter, payment.period, exclude_submission_id=submission.id)
            if meter is not None
            else None
        )
        status, consumption, note = calc.check_reading(
            reading.previous_reading,
            reading.current_reading,
            baseline,
            jump_ratio=jump_ratio,
            jump_min_kwh=jump_min_kwh,
        )
        if reading.is_manual and status == calc.READING_OK:
            status = "admin"
        reading.check_result = status
        reading.consumption = consumption
        reading.check_note = note
        if consumption is not None:
            consumptions.append(consumption)
        if status == calc.READING_BELOW_PREVIOUS:
            label = meter.name if meter is not None else "счётчик"
            issues.append(f"Показание «{label}» ниже предыдущего ({reading.previous_reading})")
        elif status == calc.READING_NO_PREVIOUS:
            label = meter.name if meter is not None else "счётчик"
            issues.append(f"Нет предыдущего показания для «{label}»")
        elif status == calc.READING_JUMP:
            label = meter.name if meter is not None else "счётчик"
            issues.append(note.replace("Расход", f"Расход по «{label}»", 1))

    # Все активные счётчики должны иметь показание в текущей версии.
    if active_meters and readings:
        missing = [m.name for m in active_meters if m.id not in by_meter]
        if missing:
            issues.append("Нет показаний по счётчикам: " + ", ".join(missing))
    return (len(issues) == 0), issues, consumptions


def _balance_before(db: Session, payment: Payment) -> Decimal:
    # С 01.01.2027 расчёты начинаются с чистого листа: справочный opening_balance
    # (расчётный баланс на 01.01.2027 для сверки в панели) в начисления не переносится.
    balance = ZERO
    for prior in _prior_payments(db, payment.owner_id, payment.period.code):
        charge = prior.charge
        if charge is None:
            tariff = period_tariff(db, prior.period)
            mop = period_mop(db, prior.period)
            charge = calc.period_charge(prior.consumption or Decimal("0"), tariff, mop)
        paid = prior.paid_total if prior.paid_total is not None else (prior.amount or Decimal("0"))
        balance = calc.closing_balance(balance, paid, charge)
    return balance


def recalc_payment(
    db: Session,
    payment: int | Payment,
    *,
    recalc_subsequent: bool = False,
    commit: bool = False,
) -> Payment:
    """Пересчитывает один платёж (и, при необходимости, все следующие периоды собственника)."""
    payment_id = payment.id if isinstance(payment, Payment) else int(payment)
    # Сессия работает с autoflush=False: сохраняем изменения (новые версии, ручные статусы),
    # иначе populate_existing при загрузке платежа может отбросить их.
    db.flush()
    target = load_payment(db, payment_id)
    if target is None:
        raise ValueError(f"Платёж {payment_id} не найден")
    payment = target
    period = payment.period
    tariff = period_tariff(db, period)
    mop = period_mop(db, period)
    old_status = payment.status
    current_sub = current_full_submission(payment)

    balance_in = _balance_before(db, payment)
    paid_total = calculate_paid_total(payment)

    reading_issues: list[str] = []
    consumption_sum: Decimal | None = None
    consumption_values: list[Decimal] = []
    has_readings = False
    if current_sub is not None and current_sub.kind == SUB_KIND_SUBMISSION:
        is_ok, reading_issues, consumption_values = evaluate_readings(db, payment, current_sub)
        has_readings = bool(current_sub.readings)
        if has_readings and len(consumption_values) == len(current_sub.readings) and is_ok:
            consumption_sum = calc.q2(sum(consumption_values, Decimal("0")))
        elif has_readings and all(r.consumption is not None for r in current_sub.readings):
            # При скачке расчёт показываем, но статус всё равно «На проверке».
            consumption_sum = calc.q2(sum((r.consumption or Decimal("0")) for r in current_sub.readings))

    manual_status = payment.manual_status
    exempt = manual_status == STATUS_EXEMPT
    if exempt:
        charge = ZERO
        consumption_sum = ZERO
    else:
        charge = calc.period_charge(consumption_sum or Decimal("0"), tariff, mop)

    due = ZERO if exempt else calc.due_amount(charge, balance_in)
    tol = calc.tolerance(due)

    auto_result = ""
    auto_reason = ""
    if manual_status == STATUS_EXEMPT:
        status = STATUS_EXEMPT
    elif manual_status == STATUS_CONFIRMED:
        status = STATUS_CONFIRMED
    elif manual_status == STATUS_REJECTED:
        status = STATUS_REJECTED
        auto_result = "rejected"
    elif current_sub is None:
        status = STATUS_PENDING
        auto_result = "pending"
    else:
        reason_parts: list[str] = []
        forced_review = False
        if current_sub.is_correction:
            forced_review = True
            reason_parts.append("Исправление ранее сданных данных — нужна проверка администратором")
        if current_sub.requires_review:
            forced_review = True
            if not current_sub.is_correction:
                reason_parts.append("Требуется проверка администратором")
        if reading_issues:
            forced_review = True
            reason_parts.extend(reading_issues)
        if not has_readings:
            forced_review = True
            reason_parts.append("Не введены показания счётчиков")

        if forced_review:
            status = STATUS_DATA_RECEIVED
            auto_result = "review"
            auto_reason = "; ".join(dict.fromkeys(reason_parts))
        else:
            outcome, shortfall = calc.reconcile(due, paid_total, tol)
            if outcome == STATUS_CONFIRMED:
                status = STATUS_CONFIRMED
                auto_result = "confirmed"
                auto_reason = ""
            else:
                status = STATUS_UNDERPAID
                auto_result = "underpaid"
                auto_reason = f"Недоплата {calc.format_money_ru(shortfall)}"

    balance_out = calc.closing_balance(balance_in, paid_total, charge)

    payment.consumption = consumption_sum
    payment.charge = charge
    payment.balance_in = balance_in
    payment.due_total = due
    payment.paid_total = paid_total
    payment.balance_out = balance_out
    payment.tolerance = tol
    payment.calc_result = status
    payment.review_reason = auto_reason if status == STATUS_DATA_RECEIVED else ""
    payment.amount = paid_total if paid_total > 0 else None
    payment.status = status
    if status == STATUS_CONFIRMED:
        if old_status != STATUS_CONFIRMED or payment.confirmed_at is None:
            payment.confirmed_at = utcnow()
    elif status in (STATUS_PENDING, STATUS_UNDERPAID, STATUS_DATA_RECEIVED, STATUS_REJECTED):
        payment.confirmed_at = None
    if exempt:
        payment.confirmed_at = None

    if current_sub is not None:
        current_sub.consumption_snapshot = consumption_sum
        current_sub.charge_snapshot = charge
        current_sub.due_snapshot = due
        current_sub.paid_total_snapshot = paid_total
        current_sub.balance_in_snapshot = balance_in
        current_sub.balance_out_snapshot = balance_out
        current_sub.tariff_snapshot = tariff
        current_sub.mop_snapshot = mop
        if auto_result:
            current_sub.auto_result = auto_result
            current_sub.auto_reason = auto_reason
        if manual_status is None:
            status_map = {
                STATUS_CONFIRMED: SUB_CONFIRMED,
                STATUS_UNDERPAID: SUB_UNDERPAID,
                STATUS_DATA_RECEIVED: SUB_RECEIVED,
            }
            if status in status_map:
                current_sub.status = status_map[status]
        elif manual_status == STATUS_CONFIRMED:
            current_sub.status = SUB_CONFIRMED
            current_sub.requires_review = False
    db.flush()

    if recalc_subsequent:
        later = list(
            db.scalars(
                select(Payment)
                .join(Payment.period)
                .where(Payment.owner_id == payment.owner_id, Period.code > period.code)
                .order_by(Period.code)
            )
            .unique()
            .all()
        )
        for nxt in later:
            recalc_payment(db, nxt.id, recalc_subsequent=False, commit=False)
    if commit:
        db.commit()
    return payment


def recalc_all_payments(
    db: Session,
    *,
    owner_id: int | None = None,
    from_period_code: str | None = None,
    commit: bool = False,
) -> int:
    """Детерминированный пересчёт всех платежей (или одного собственника) по порядку периодов."""
    owner_query = select(Owner.id).where(Owner.is_payer.is_(True))
    if owner_id is not None:
        owner_query = owner_query.where(Owner.id == owner_id)
    owner_ids = list(db.scalars(owner_query.order_by(Owner.id)).all())
    if not owner_ids:
        return 0
    if owner_id is not None:
        payments = list(
            db.scalars(
                select(Payment)
                .join(Payment.period)
                .where(Payment.owner_id == owner_id)
                .order_by(Period.code)
            ).all()
        )
    else:
        payments = list(
            db.scalars(
                select(Payment)
                .join(Payment.period)
                .where(Payment.owner_id.in_(owner_ids))
                .order_by(Payment.owner_id, Period.code)
            ).all()
        )
    count = 0
    for p in payments:
        if from_period_code is not None and p.period.code < from_period_code:
            continue
        recalc_payment(db, p.id, recalc_subsequent=False, commit=False)
        count += 1
    if commit:
        db.commit()
    return count


def apply_manual_readings(
    db: Session,
    payment: Payment,
    readings_values: dict[int, Decimal | None],
    actor: str = "admin",
) -> tuple[bool, str]:
    """Администратор исправляет показания текущей версии и запускает пересчёт."""
    current_sub = current_full_submission(payment)
    if current_sub is None:
        return False, "Нет активной версии с показаниями для исправления."
    updated = 0
    for reading in current_sub.readings:
        if reading.meter_id in readings_values and readings_values[reading.meter_id] is not None:
            reading.current_reading = readings_values[reading.meter_id]
            reading.is_manual = True
            updated += 1
    if not updated:
        return False, "Не указано ни одного показания."
    evaluate_readings(db, payment, current_sub, refresh_previous=True)
    recalc_payment(db, payment.id, recalc_subsequent=True, commit=False)
    return True, "Показания сохранены и пересчитаны."


def readings_summary(submission: Submission | None) -> tuple[Decimal | None, Decimal | None]:
    """Сумма текущих показаний и расхода по версии (None, если данных нет)."""
    if submission is None or not submission.readings:
        return None, None
    reading_sum = calc.q2(sum((r.current_reading or Decimal("0") for r in submission.readings), Decimal("0")))
    if any(r.current_reading is None for r in submission.readings):
        reading_sum = None
    if any(r.consumption is None for r in submission.readings):
        kwh = None
    else:
        kwh = calc.q2(sum((r.consumption or Decimal("0") for r in submission.readings), Decimal("0")))
    return reading_sum, kwh


def last_paid_info(db: Session, payment: Payment) -> dict:
    """Последнее подтверждённое показание и оплаченные кВт·ч (до текущего периода)."""
    rows = list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .where(Payment.owner_id == payment.owner_id, Period.code < payment.period.code)
            .options(*_payment_eager())
            .order_by(Period.code.desc())
        )
        .unique()
        .all()
    )
    for prior in rows:
        if prior.status != STATUS_CONFIRMED:
            continue
        sub = current_full_submission(prior)
        reading, kwh = readings_summary(sub)
        if sub is not None and sub.readings:
            return {
                "source": "period",
                "payment": prior,
                "period": prior.period,
                "reading": reading if reading is not None else sub.readings[0].current_reading,
                "kwh": kwh if kwh is not None else calc.q2(sum((r.consumption or 0) for r in sub.readings)),
                "readings": sub.readings,
            }
    meters = _active_meters(db, payment.owner_id)
    if meters:
        base_readings = [m.base_reading for m in meters if m.base_reading is not None]
        base_readings_all = all(m.base_reading is not None for m in meters)
        base_kwh = [m.base_consumption for m in meters if m.base_consumption is not None]
        return {
            "source": "base",
            "payment": None,
            "period": None,
            "reading": calc.q2(sum(base_readings, Decimal("0"))) if base_readings and base_readings_all else None,
            "kwh": calc.q2(sum(base_kwh, Decimal("0"))) if base_kwh else None,
            "readings": [],
        }
    return {"source": "none", "payment": None, "period": None, "reading": None, "kwh": None, "readings": []}


def ensure_meter_for_owner(db: Session, owner: Owner) -> Meter:
    """Если у собственника ещё нет счётчиков, создаёт один основной."""
    meters = _active_meters(db, owner.id)
    if meters:
        return meters[0]
    meter = Meter(owner_id=owner.id, name="основной", sort_order=0, is_active=True)
    db.add(meter)
    db.flush()
    return meter


def latest_submitted_info(db: Session, owner: Owner) -> dict:
    """Справочно: последние сданные показания собственника (или база из Excel, если сдач ещё не было)."""
    sub = db.scalar(
        select(Submission)
        .join(Submission.payment)
        .join(Payment.period)
        .where(
            Payment.owner_id == owner.id,
            Submission.kind == SUB_KIND_SUBMISSION,
            Submission.submitted_at.is_not(None),
            Submission.status.notin_([SUB_DRAFT, SUB_CANCELLED, SUB_ARCHIVED, SUB_REJECTED]),
        )
        .options(
            joinedload(Submission.payment).joinedload(Payment.period),
            selectinload(Submission.readings).selectinload(MeterReading.meter),
            selectinload(Submission.files),
        )
        .order_by(Period.code.desc(), Submission.submitted_at.desc(), Submission.attempt_no.desc())
        .limit(1)
    )
    if sub is not None and sub.readings:
        readings = sorted(
            sub.readings,
            key=lambda r: (r.meter.sort_order if r.meter is not None else 0, r.id or 0),
        )
        items = [
            {
                "meter": r.meter,
                "meter_name": r.meter.name if r.meter is not None else "счётчик",
                "previous": r.previous_reading,
                "current": r.current_reading,
                "consumption": r.consumption,
                "check_result": r.check_result,
                "check_note": r.check_note,
            }
            for r in readings
        ]
        current_values = [r.current_reading for r in readings]
        reading_sum = (
            calc.q2(sum((v or Decimal("0") for v in current_values), Decimal("0")))
            if current_values and all(v is not None for v in current_values)
            else None
        )
        cons_values = [r.consumption for r in readings]
        kwh = (
            calc.q2(sum((v or Decimal("0") for v in cons_values), Decimal("0")))
            if cons_values and all(v is not None for v in cons_values)
            else None
        )
        submitted_local = to_local_naive(db, sub.submitted_at)
        values_text = "; ".join(f"{it['meter_name']}: {it['current'] if it['current'] is not None else '—'}" for it in items)
        if len(items) == 1:
            brief = (
                f"{items[0]['current'] if items[0]['current'] is not None else '—'}"
                f" (расход {kwh if kwh is not None else '—'} кВт·ч"
                + (f", {submitted_local.strftime('%d.%m.%Y')}" if submitted_local else "")
                + f", {SUB_LABELS.get(sub.status, sub.status)})"
            )
        else:
            brief = (
                f"{values_text} (итого {reading_sum if reading_sum is not None else '—'}"
                + (f", расход {kwh} кВт·ч" if kwh is not None else "")
                + (f", {submitted_local.strftime('%d.%m.%Y')}" if submitted_local else "")
                + ")"
            )
        return {
            "source": "submission",
            "has_data": True,
            "items": items,
            "reading_sum": reading_sum,
            "kwh": kwh,
            "submitted_at": submitted_local,
            "submitted_at_utc": sub.submitted_at,
            "period": sub.payment.period if sub.payment is not None else None,
            "payment": sub.payment,
            "submission": sub,
            "status": sub.status,
            "status_label": SUB_LABELS.get(sub.status, sub.status),
            "brief": brief,
        }

    meters = _active_meters(db, owner.id)
    items = [
        {
            "meter": m,
            "meter_name": m.name,
            "previous": None,
            "current": m.base_reading,
            "consumption": m.base_consumption,
            "check_result": "",
            "check_note": m.base_note,
        }
        for m in meters
    ]
    current_values = [m.base_reading for m in meters]
    has_base = bool(meters) and all(v is not None for v in current_values)
    reading_sum = calc.q2(sum((v or Decimal("0") for v in current_values), Decimal("0"))) if has_base else None
    base_kwh_values = [m.base_consumption for m in meters if m.base_consumption is not None]
    kwh = calc.q2(sum(base_kwh_values, Decimal("0"))) if base_kwh_values else None
    values_text = "; ".join(f"{it['meter_name']}: {it['current'] if it['current'] is not None else '—'}" for it in items)
    if not meters:
        brief = "нет данных"
    elif has_base:
        brief = (
            f"база Excel: {values_text}"
            + (f" (итого {reading_sum}, обычный расход {kwh} кВт·ч)" if len(items) > 1 and kwh is not None else "")
        )
    else:
        brief = f"база Excel не задана ({values_text})"
    return {
        "source": "base",
        "has_data": has_base,
        "items": items,
        "reading_sum": reading_sum,
        "kwh": kwh,
        "submitted_at": None,
        "submitted_at_utc": None,
        "period": None,
        "payment": None,
        "submission": None,
        "status": "",
        "status_label": "База Excel",
        "brief": brief,
    }


def format_breakdown(db: Session, payment: Payment, submission: Submission | None = None) -> str:
    """Текст расшифровки расчёта для бота и панели."""
    period = payment.period
    tariff = period_tariff(db, period)
    mop = period_mop(db, period)
    lines: list[str] = []
    sub = submission if submission is not None else current_full_submission(payment)
    if sub is not None and sub.kind == SUB_KIND_SUBMISSION and sub.readings:
        readings = sorted(sub.readings, key=lambda r: r.id or 0)
        if len(readings) == 1:
            r = readings[0]
            lines.append(
                f"Показание: {r.previous_reading if r.previous_reading is not None else '—'} → "
                f"{r.current_reading if r.current_reading is not None else '—'}, "
                f"расход {r.consumption if r.consumption is not None else '—'} кВт·ч"
            )
        else:
            total_now = sum((r.current_reading or Decimal("0") for r in readings), Decimal("0"))
            total_kwh = sum((r.consumption or Decimal("0") for r in readings), Decimal("0"))
            parts = []
            for r in readings:
                label = r.meter.name if r.meter is not None else "счётчик"
                parts.append(
                    f"{label}: {r.previous_reading if r.previous_reading is not None else '—'} → "
                    f"{r.current_reading if r.current_reading is not None else '—'}"
                )
            lines.append("Показания: " + "; ".join(parts))
            lines.append(f"Итого показание {calc.q2(total_now)}, расход {calc.q2(total_kwh)} кВт·ч")
        if any(r.check_result != calc.READING_OK for r in readings):
            for r in readings:
                if r.check_result != calc.READING_OK and r.check_note:
                    label = r.meter.name if r.meter is not None else "счётчик"
                    lines.append(f"Проверка «{label}»: {r.check_note}")
    elif sub is not None and sub.kind == SUB_KIND_ADDITIONAL:
        lines.append("Доплата по новому чеку (без повторного начисления МОП)")
    if payment.consumption is not None:
        lines.append(
            f"Начислено: {payment.consumption} кВт·ч × {tariff} ₽ + МОП {calc.format_money_ru(mop)} = "
            f"{calc.format_money_ru(payment.charge)}"
        )
    else:
        lines.append(f"Начислено: МОП {calc.format_money_ru(mop)} (показания не рассчитаны)")
    if payment.balance_in:
        if payment.balance_in > 0:
            lines.append(f"Переплата на начало периода: {calc.format_money_ru(payment.balance_in)}")
        else:
            lines.append(f"Долг на начало периода: {calc.format_money_ru(-payment.balance_in)}")
    lines.append(f"К оплате: {calc.format_money_ru(payment.due_total)}")
    lines.append(f"Оплачено по чекам: {calc.format_money_ru(payment.paid_total)}")
    if payment.status == STATUS_UNDERPAID:
        shortfall = max(Decimal("0.00"), calc.q2((payment.due_total or 0) - (payment.paid_total or 0)))
        lines.append(f"Недоплата: {calc.format_money_ru(shortfall)} (допуск {calc.format_money_ru(payment.tolerance)})")
    if payment.balance_out is not None:
        if payment.balance_out > 0:
            lines.append(f"Переплата (в следующий период): {calc.format_money_ru(payment.balance_out)}")
        elif payment.balance_out < 0:
            lines.append(f"Долг (в следующий период): {calc.format_money_ru(-payment.balance_out)}")
        else:
            lines.append("Баланс: 0 ₽")
    return "\n".join(lines)


def queue_reasons_text(payment: Payment) -> str:
    if payment.review_reason:
        return payment.review_reason
    return "Требуется проверка администратором"
