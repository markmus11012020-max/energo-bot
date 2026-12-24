from __future__ import annotations

from dataclasses import dataclass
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
    SUB_DRAFT,
    SUBMITTED_STATUSES,
    UNPAID_STATUSES,
)
from ..models import Owner, Payment, Period, Submission
from .periods import format_date_ru, period_label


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

    @property
    def all_submitted(self) -> bool:
        return self.total_due > 0 and self.submitted >= self.total_due


def _payment_eager():
    return (
        joinedload(Payment.owner),
        joinedload(Payment.period),
        selectinload(Payment.submissions).selectinload(Submission.files),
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
    amount_confirmed = Decimal("0")
    for payment in payments:
        counts[payment.status] = counts.get(payment.status, 0) + 1
        if payment.status == STATUS_CONFIRMED and payment.amount is not None:
            amount_confirmed += Decimal(payment.amount)
    exempt = counts[STATUS_EXEMPT]
    total_due = total - exempt
    confirmed = counts[STATUS_CONFIRMED]
    on_review = counts[STATUS_DATA_RECEIVED]
    submitted = confirmed + on_review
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
                Payment.status.in_(list(UNPAID_STATUSES)),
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
    return (
        f"Электроэнергия · {period.title} (оплата за {period.payment_for})\n"
        f"На {date_str}: сдали {summary.submitted} из {summary.total_due}, "
        f"не сдали {summary.not_submitted}{exempt_part}. "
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
        f"Подтверждено: {summary.confirmed} · На проверке: {summary.on_review}",
        f"Не сдали: {summary.not_submitted}",
    ]
    if summary.exempt:
        lines.append(f"Освобождено: {summary.exempt}")
    return "\n".join(lines)


def admin_summary_text(period: Period, summary: PeriodSummary, payments: list[Payment], today: date) -> str:
    lines = [
        f"Данные о платежах · {period.title} (оплата за {period.payment_for})",
        f"Срок оплаты: до {format_date_ru(period.due_date)} · статус периода: "
        f"{'открыт' if period.status == PERIOD_STATUS_OPEN else 'закрыт'}",
        "",
        f"Сдали: {summary.submitted} из {summary.total_due} "
        f"(подтверждено {summary.confirmed}, на проверке {summary.on_review})",
        f"Не сдали: {summary.not_submitted} (не сдано {summary.pending}, отклонено {summary.rejected})"
        + (f" · освобождено {summary.exempt}" if summary.exempt else ""),
    ]
    if summary.amount_confirmed:
        lines.append(f"Сумма подтверждённых оплат: {format_money(summary.amount_confirmed)}")
    lines.append("")
    for payment in payments:
        if not payment.owner.is_payer:
            continue
        label = STATUS_LABELS.get(payment.status, payment.status)
        extra = ""
        if payment.amount is not None:
            extra += f", {format_money(payment.amount)}"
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


def owner_payment_line(payment: Payment, local_submitted_at: datetime | None = None) -> str:
    label = period_label(payment.period)
    status = STATUS_LABELS.get(payment.status, payment.status)
    parts = [f"• {label} — {status.lower()}"]
    extras: list[str] = []
    if payment.amount is not None:
        amount = format_money(payment.amount)
        if payment.status == STATUS_CONFIRMED:
            extras.append(f"сумма {amount}")
        else:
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
    if extras:
        parts.append(" (" + ", ".join(extras) + ")")
    return "".join(parts)
