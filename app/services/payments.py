from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..constants import (
    FINAL_STATUSES,
    PERIOD_STATUS_OPEN,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_EXEMPT,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_REJECTED,
    STATUS_UNDERPAID,
    SUB_DRAFT,
    SUBMITTED_STATUSES,
    UNPAID_STATUSES,
)
from ..models import MeterReading, Owner, Payment, Period, Submission
from . import billing, calc
from .periods import format_date_ru, period_label, period_mop, period_tariff


@dataclass
class PeriodSummary:
    period_id: int
    total: int
    exempt: int
    total_due: int
    confirmed: int
    on_review: int
    submitted: int
    pending: int
    rejected: int
    not_submitted: int
    percent: int
    amount_confirmed: Decimal
    underpaid: int = 0
    amount_paid_all: Decimal = field(default_factory=lambda: Decimal("0.00"))
    amount_underpaid: Decimal = field(default_factory=lambda: Decimal("0.00"))
    amount_due_total: Decimal = field(default_factory=lambda: Decimal("0.00"))

    @property
    def all_submitted(self) -> bool:
        return self.total_due > 0 and self.submitted >= self.total_due


def _payment_eager():
    return (
        joinedload(Payment.owner),
        joinedload(Payment.period),
        selectinload(Payment.submissions).selectinload(Submission.files),
        selectinload(Payment.submissions).selectinload(Submission.readings).selectinload(MeterReading.meter),
    )


def get_payment_full(db: Session, payment_id: int) -> Payment | None:
    return db.scalar(select(Payment).where(Payment.id == payment_id).options(*_payment_eager()))


def get_payments_for_period(db: Session, period_id: int) -> list[Payment]:
    return list(
        db.scalars(
            select(Payment)
            .where(Payment.period_id == period_id)
            .join(Payment.owner)
            .options(*_payment_eager())
            .order_by(Owner.id)
        )
        .unique()
        .all()
    )


def summary_for_period(db: Session, period_id: int) -> PeriodSummary:
    payments = db.scalars(
        select(Payment).where(Payment.period_id == period_id)
    ).all()
    total = len(payments)
    counts = {status: 0 for status in STATUS_LABELS}
    amount_confirmed = Decimal("0.00")
    amount_underpaid = Decimal("0.00")
    amount_paid_all = Decimal("0.00")
    amount_due_total = Decimal("0.00")
    for payment in payments:
        counts[payment.status] = counts.get(payment.status, 0) + 1
        paid = payment.paid_total if payment.paid_total is not None else payment.amount
        if paid is not None:
            amount_paid_all += Decimal(paid)
        if payment.status != STATUS_EXEMPT and payment.due_total is not None:
            amount_due_total += Decimal(payment.due_total)
        if payment.status == STATUS_CONFIRMED and paid is not None:
            amount_confirmed += Decimal(paid)
        if payment.status == STATUS_UNDERPAID and paid is not None:
            amount_underpaid += Decimal(paid)
    exempt = counts[STATUS_EXEMPT]
    total_due = total - exempt
    confirmed = counts[STATUS_CONFIRMED]
    on_review = counts[STATUS_DATA_RECEIVED]
    underpaid = counts[STATUS_UNDERPAID]
    submitted = confirmed + on_review + underpaid
    pending = counts[STATUS_PENDING]
    rejected = counts[STATUS_REJECTED]
    not_submitted = pending + rejected
    percent = int(round(submitted * 100 / total_due)) if total_due else 0
    return PeriodSummary(
        period_id=period_id,
        total=total,
        exempt=exempt,
        total_due=total_due,
        confirmed=confirmed,
        on_review=on_review,
        submitted=submitted,
        pending=pending,
        rejected=rejected,
        not_submitted=not_submitted,
        percent=percent,
        amount_confirmed=amount_confirmed,
        underpaid=underpaid,
        amount_paid_all=amount_paid_all,
        amount_underpaid=amount_underpaid,
        amount_due_total=amount_due_total,
    )


def latest_submission(payment: Payment) -> Submission | None:
    if not payment.submissions:
        return None
    return max(payment.submissions, key=lambda s: s.attempt_no)


def current_draft_submission(payment: Payment) -> Submission | None:
    for sub in sorted(payment.submissions, key=lambda s: s.attempt_no, reverse=True):
        if sub.status == SUB_DRAFT:
            return sub
    return None


def draft_partial_status(payment: Payment) -> str | None:
    """Возвращает 'receipt_only', если в текущем черновике есть чек, но нет показаний."""
    draft = current_draft_submission(payment)
    if draft is None:
        return None
    if draft.receipt is not None and draft.meter is None:
        return "receipt_only"
    return None


def debt_reason(payment: Payment) -> str:
    if payment.status == STATUS_REJECTED:
        comment = (payment.admin_comment or "").strip()
        if comment:
            short = comment.replace("\n", " ")
            if len(short) > 120:
                short = short[:117] + "…"
            return f"отклонено: {short}"
        return "отклонено, нужно сдать заново"
    if draft_partial_status(payment) == "receipt_only":
        return "получен чек, нужно фото показаний"
    return "не сдано"


def debt_period_line(payment: Payment) -> str:
    return f"• {period_label(payment.period)} — {debt_reason(payment)}"


def eligible_payments_for_owner(db: Session, owner: Owner, today: date) -> list[Payment]:
    """Периоды, доступные для сдачи и переподачи: все открытые, включая уже сданные и подтверждённые."""
    if not owner.is_payer:
        return []
    payments = list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .where(
                Payment.owner_id == owner.id,
                Period.status == PERIOD_STATUS_OPEN,
                Period.opens_at <= today,
                Payment.status != STATUS_EXEMPT,
            )
            .options(*_payment_eager())
            .order_by(Period.due_date)
        )
        .unique()
        .all()
    )
    return payments


def owner_payments(db: Session, owner_id: int) -> list[Payment]:
    return list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .where(Payment.owner_id == owner_id)
            .options(joinedload(Payment.period), selectinload(Payment.submissions).selectinload(Submission.files))
            .order_by(Period.due_date.desc())
        )
        .unique()
        .all()
    )


def overdue_payments(db: Session, today: date) -> list[Payment]:
    """Просроченные незакрытые оплаты по открытым периодам (для ЛС-напоминаний)."""
    return list(
        db.scalars(
            select(Payment)
            .join(Payment.period)
            .join(Payment.owner)
            .where(
                Period.status == PERIOD_STATUS_OPEN,
                Period.due_date < today,
                Period.opens_at <= today,
                Payment.status.in_(list(UNPAID_STATUSES)),
                Owner.max_user_id.is_not(None),
            )
            .options(*_payment_eager())
            .order_by(Owner.id, Period.due_date)
        )
        .unique()
        .all()
    )


def general_reminder_targets(db: Session, period: Period, include_all: bool = False) -> list[Payment]:
    payments = get_payments_for_period(db, period.id)
    targets: list[Payment] = []
    for payment in payments:
        owner = payment.owner
        if owner.max_user_id is None or owner.dm_unavailable:
            continue
        if payment.status == STATUS_EXEMPT:
            continue
        if not include_all and payment.status in FINAL_STATUSES:
            continue
        targets.append(payment)
    return targets


def summary_text_for_chat(period: Period, summary: PeriodSummary, today: date) -> str:
    date_str = today.strftime("%d.%m.%Y")
    if period.opens_at > today:
        return (
            f"Электроэнергия · {period.title} (оплата за {period.payment_for})\n"
            f"Период откроется {format_date_ru(period.opens_at)}. Срок оплаты — до {format_date_ru(period.due_date)}."
        )
    exempt_part = f", освобождено {summary.exempt}" if summary.exempt else ""
    underpaid_part = f", недоплата {summary.underpaid}" if summary.underpaid else ""
    return (
        f"Электроэнергия · {period.title} (оплата за {period.payment_for})\n"
        f"На {date_str}: сдали {summary.submitted} из {summary.total_due}, "
        f"не сдали {summary.not_submitted}{underpaid_part}{exempt_part}. "
        f"Срок оплаты — до {format_date_ru(period.due_date)}."
    )


def public_summary_text(period: Period, summary: PeriodSummary, today: date) -> str:
    if period.opens_at > today:
        return (
            f"Электроэнергия · {period.title} (оплата за {period.payment_for})\n"
            f"Срок оплаты: до {format_date_ru(period.due_date)}\n\n"
            f"Период откроется {format_date_ru(period.opens_at)}."
        )
    lines = [
        f"Электроэнергия · {period.title} (оплата за {period.payment_for})",
        f"Срок оплаты: до {format_date_ru(period.due_date)}",
        "",
        f"Сдали данные: {summary.submitted} из {summary.total_due}",
        f"Подтверждено: {summary.confirmed} · На проверке: {summary.on_review}"
        + (f" · Недоплата: {summary.underpaid}" if summary.underpaid else ""),
        f"Не сдали: {summary.not_submitted}",
    ]
    if summary.exempt:
        lines.append(f"Освобождено: {summary.exempt}")
    return "\n".join(lines)


def admin_summary_text(
    period: Period, summary: PeriodSummary, payments: list[Payment], today: date, db: Session | None = None
) -> str:
    if db is not None:
        tariff_value = period_tariff(db, period)
        mop_value = period_mop(db, period)
    else:
        tariff_value = period.tariff
        mop_value = period.mop
    tariff_text = f"{tariff_value:f}".rstrip("0").rstrip(".") if tariff_value is not None else "—"
    lines = [
        f"Данные о платежах · {period.title} (оплата за {period.payment_for})",
        f"Срок оплаты: до {format_date_ru(period.due_date)} · статус периода: "
        f"{'открыт' if period.status == PERIOD_STATUS_OPEN else 'закрыт'}",
        f"Тариф: {tariff_text} ₽/кВт·ч · МОП: "
        f"{format_money(mop_value) if mop_value is not None else '—'}",
        "",
        f"Сдали: {summary.submitted} из {summary.total_due} "
        f"(подтверждено {summary.confirmed}, на проверке {summary.on_review}"
        + (f", недоплата {summary.underpaid}" if summary.underpaid else "")
        + ")",
        f"Не сдали: {summary.not_submitted} (не сдано {summary.pending}, отклонено {summary.rejected})"
        + (f" · освобождено {summary.exempt}" if summary.exempt else ""),
    ]
    if summary.amount_paid_all:
        lines.append(
            f"Начислено: {format_money(summary.amount_due_total)} · оплачено: {format_money(summary.amount_paid_all)}"
        )
    lines.append("")
    for payment in payments:
        if not payment.owner.is_payer:
            continue
        label = STATUS_LABELS.get(payment.status, payment.status)
        extra_parts: list[str] = []
        paid = payment.paid_total if payment.paid_total is not None else payment.amount
        if paid is not None and (paid or payment.status in (STATUS_CONFIRMED, STATUS_UNDERPAID)):
            extra_parts.append(f"{format_money(paid)}")
        if payment.consumption is not None and payment.status in (STATUS_CONFIRMED, STATUS_UNDERPAID):
            extra_parts.append(f"{payment.consumption} кВт·ч")
        extra = (", " + ", ".join(extra_parts)) if extra_parts else ""
        if payment.status == STATUS_REJECTED and payment.admin_comment:
            extra += f" — {payment.admin_comment.strip().splitlines()[0][:70]}"
        display_name = payment.owner.full_name + (f" ({payment.owner.unit})" if payment.owner.unit else "")
        lines.append(f"• {display_name}{extra} — {label.lower()}")
    text = "\n".join(lines)
    if len(text) > 3900:
        text = text[:3870].rstrip() + "\n… Список сокращён, полностью — в панели."
    return text


def format_money(value: Decimal | int | float | None) -> str:
    if value is None:
        return "—"
    try:
        amount = Decimal(value).quantize(Decimal("0.01"))
    except Exception:
        return "—"
    sign = "−" if amount < 0 else ""
    amount = abs(amount)
    whole = int(amount)
    frac = int((amount - whole) * 100)
    grouped = f"{whole:,}".replace(",", " ")
    if frac:
        return f"{sign}{grouped},{frac:02d} ₽"
    return f"{sign}{grouped} ₽"


def latest_submission_status_label(payment: Payment) -> str:
    sub = latest_submission(payment)
    if sub is None:
        return ""
    return sub.status


def owner_payment_line(
    payment: Payment, local_submitted_at: datetime | None = None, last_paid: dict | None = None
) -> str:
    label = period_label(payment.period)
    status = STATUS_LABELS.get(payment.status, payment.status)
    parts = [f"• {label} — {status.lower()}"]
    extras: list[str] = []
    paid = payment.paid_total if payment.paid_total is not None else payment.amount
    current_sub = billing.current_full_submission(payment)
    reading_sum, kwh = billing.readings_summary(current_sub)

    if payment.status == STATUS_CONFIRMED:
        if paid is not None:
            extras.append(f"оплачено {format_money(paid)}")
        if payment.consumption is not None or kwh is not None:
            extras.append(f"{payment.consumption if payment.consumption is not None else kwh} кВт·ч")
        if reading_sum is not None:
            extras.append(f"показание {reading_sum}")
        elif payment.amount is not None and paid is None:
            extras.append(f"сумма {format_money(payment.amount)}")
    elif payment.status == STATUS_UNDERPAID:
        due = payment.due_total or Decimal("0")
        paid_val = paid or Decimal("0")
        shortfall = max(Decimal("0"), calc.q2(due - paid_val))
        extras.append(f"к оплате {format_money(due)}")
        extras.append(f"оплачено {format_money(paid_val)}")
        extras.append(f"недоплата {format_money(shortfall)}")
        if payment.consumption is not None:
            extras.append(f"{payment.consumption} кВт·ч")
    elif payment.status == STATUS_DATA_RECEIVED:
        if payment.consumption is not None:
            extras.append(f"{payment.consumption} кВт·ч")
        if payment.review_reason:
            reason = payment.review_reason.strip().replace("\n", " ")
            if len(reason) > 140:
                reason = reason[:137] + "…"
            extras.append(f"проверяется: {reason}")
        elif paid:
            extras.append(f"указано {format_money(paid)}")
    else:
        if payment.amount is not None:
            amount = format_money(payment.amount)
            if payment.status == STATUS_PENDING:
                extras.append(f"указано {amount}")
    if local_submitted_at and payment.status in SUBMITTED_STATUSES:
        extras.append(f"от {local_submitted_at.strftime('%d.%m.%Y')}")
    if payment.status == STATUS_REJECTED and payment.admin_comment:
        comment = payment.admin_comment.strip().replace("\n", " ")
        if len(comment) > 160:
            comment = comment[:157] + "…"
        extras.append(f"причина: {comment}")
    if draft_partial_status(payment) == "receipt_only":
        extras.append("чек получен, осталось фото показаний")
    if last_paid and payment.status not in (STATUS_CONFIRMED,):
        if last_paid.get("reading") is not None or last_paid.get("kwh") is not None:
            lp = []
            if last_paid.get("kwh") is not None:
                lp.append(f"{last_paid['kwh']} кВт·ч")
            if last_paid.get("reading") is not None:
                lp.append(f"показание {last_paid['reading']}")
            extras.append("последнее оплаченное: " + ", ".join(lp))
    if extras:
        parts.append(" (" + ", ".join(extras) + ")")
    return "".join(parts)
