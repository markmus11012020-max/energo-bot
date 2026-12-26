from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .constants import STATUS_PENDING, SUB_KIND_SUBMISSION, utcnow
from .db import Base


class Owner(Base):
    __tablename__ = "owners"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    share: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    is_payer: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # Баланс на 01.01.2027 до первого начисления: >0 — переплата, <0 — долг.
    opening_balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    opening_balance_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    opening_balance_manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    source_key: Mapped[str | None] = mapped_column(String(80), unique=True, index=True, nullable=True)

    max_user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    invite_token: Mapped[str] = mapped_column(String(96), unique=True, nullable=False, index=True)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dm_unavailable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dm_error: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    payments: Mapped[list["Payment"]] = relationship(back_populates="owner")
    meters: Mapped[list["Meter"]] = relationship(
        back_populates="owner", order_by="Meter.sort_order", cascade="all, delete-orphan"
    )


class Meter(Base):
    __tablename__ = "meters"
    __table_args__ = (UniqueConstraint("owner_id", "name", name="uq_meter_owner_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), default="основной", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    base_reading: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    base_consumption: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    base_note: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[Owner] = relationship(back_populates="meters")
    readings: Mapped[list["MeterReading"]] = relationship(back_populates="meter")


class Period(Base):
    __tablename__ = "periods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(7), unique=True, nullable=False)  # YYYY-MM
    title: Mapped[str] = mapped_column(String(80), nullable=False)  # Январь 2027
    payment_for: Mapped[str] = mapped_column(String(80), nullable=False)  # декабрь 2026
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    opens_at: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    tariff: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    mop: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    payments: Mapped[list["Payment"]] = relationship(back_populates="period")


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("period_id", "owner_id", name="uq_payment_period_owner"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    period_id: Mapped[int] = mapped_column(ForeignKey("periods.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), default=STATUS_PENDING, nullable=False, index=True)
    # Сумма к оплате/подтверждённая сумма (для совместимости и экспорта — равна paid_total после пересчёта).
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    # Снимок детерминированного расчёта (обновляется billing.recalc_payment).
    consumption: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    charge: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    balance_in: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    due_total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    paid_total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    balance_out: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    tolerance: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    calc_result: Mapped[str] = mapped_column(String(30), default="", nullable=False)
    review_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Ручное решение администратора: confirmed / rejected / exempt. None — автоматический режим.
    manual_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    manual_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    admin_comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_submission_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    period: Mapped[Period] = relationship(back_populates="payments")
    owner: Mapped[Owner] = relationship(back_populates="payments")
    submissions: Mapped[list["Submission"]] = relationship(
        back_populates="payment", order_by="Submission.attempt_no"
    )
    readings: Mapped[list["MeterReading"]] = relationship(back_populates="payment")


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (UniqueConstraint("payment_id", "attempt_no", name="uq_submission_attempt"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    kind: Mapped[str] = mapped_column(String(30), default=SUB_KIND_SUBMISSION, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_correction: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    requires_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    amount_declared: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    # Снимок расчёта на момент этой версии (старые версии сохраняют свои цифры).
    consumption_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    charge_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    due_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    paid_total_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    balance_in_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    balance_out_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    tariff_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    mop_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    auto_result: Mapped[str] = mapped_column(String(30), default="", nullable=False)
    auto_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)

    receipt_received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    meter_received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    payment: Mapped[Payment] = relationship(back_populates="submissions")
    files: Mapped[list["StoredFile"]] = relationship(
        back_populates="submission", order_by="StoredFile.id"
    )
    readings: Mapped[list["MeterReading"]] = relationship(
        back_populates="submission", order_by="MeterReading.id", cascade="all, delete-orphan"
    )

    def file_of_kind(self, kind: str) -> "StoredFile | None":
        for file in self.files:
            if file.kind == kind:
                return file
        return None

    @property
    def receipt(self) -> "StoredFile | None":
        return self.file_of_kind("receipt")

    @property
    def meter(self) -> "StoredFile | None":
        return self.file_of_kind("meter")


class MeterReading(Base):
    __tablename__ = "meter_readings"
    __table_args__ = (UniqueConstraint("submission_id", "meter_id", name="uq_reading_submission_meter"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), nullable=False, index=True)
    meter_id: Mapped[int] = mapped_column(ForeignKey("meters.id", ondelete="CASCADE"), nullable=False, index=True)
    previous_reading: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    current_reading: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    consumption: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    check_result: Mapped[str] = mapped_column(String(30), default="ok", nullable=False)
    check_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    submission: Mapped[Submission] = relationship(back_populates="readings")
    payment: Mapped[Payment] = relationship(back_populates="readings")
    meter: Mapped[Meter] = relationship(back_populates="readings")


class StoredFile(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id", ondelete="CASCADE"), nullable=False, index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), nullable=False, index=True)
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # receipt | meter
    original_name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)  # относительный путь внутри data/files
    mime: Mapped[str] = mapped_column(String(120), default="application/octet-stream", nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    submission: Mapped[Submission | None] = relationship(back_populates="files")


class DialogState(Base):
    __tablename__ = "dialog_states"

    owner_id: Mapped[int] = mapped_column(ForeignKey("owners.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[str] = mapped_column(String(30), default="idle", nullable=False)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True)
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="SET NULL"), nullable=True
    )
    context: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class NotificationLog(Base):
    __tablename__ = "notification_log"
    __table_args__ = (
        Index("ix_notification_owner_kind_created", "owner_id", "kind", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("owners.id", ondelete="SET NULL"), nullable=True)
    period_id: Mapped[int | None] = mapped_column(ForeignKey("periods.id", ondelete="SET NULL"), nullable=True)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), default="max_dm", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="sent", nullable=False)  # sent | failed | skipped
    dedup_key: Mapped[str | None] = mapped_column(String(160), unique=True, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    max_message_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(80), default="admin", nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    entity_id: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    details: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ProcessedUpdate(Base):
    __tablename__ = "processed_updates"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    update_type: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    raw_json: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class HistoryMonth(Base):
    __tablename__ = "history_months"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(7), unique=True, nullable=False)  # YYYY-MM
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    sheet_name: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    block_row: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tariff: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    total_billed: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    total_paid: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    entries_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    entries: Mapped[list["HistoryEntry"]] = relationship(
        back_populates="month", order_by="HistoryEntry.id", cascade="all, delete-orphan"
    )


class HistoryEntry(Base):
    __tablename__ = "history_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month_id: Mapped[int] = mapped_column(
        ForeignKey("history_months.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("owners.id", ondelete="SET NULL"), nullable=True, index=True
    )
    slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_row: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    owner_label: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    charged: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    paid: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    has_error: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    matched: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    details_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    month: Mapped[HistoryMonth] = relationship(back_populates="entries")
    owner: Mapped[Owner | None] = relationship()


class ImportIssue(Base):
    __tablename__ = "import_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(20), default="excel", nullable=False)
    issue_type: Mapped[str] = mapped_column(String(40), default="import_error", nullable=False)
    period_code: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("owners.id", ondelete="SET NULL"), nullable=True, index=True
    )
    owner_label: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    premise: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    source_sheet: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    field: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    raw_value: Mapped[str] = mapped_column(Text, default="", nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False, index=True)
    resolution: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resolved_by: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
