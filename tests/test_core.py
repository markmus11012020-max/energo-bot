from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.constants import (
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_EXEMPT,
    STATUS_REJECTED,
)
from app.db import new_session
from app.models import Payment, Period
from app.services import admin_actions
from app.services.periods import (
    ensure_periods,
    format_date_ru,
    period_label,
    period_meta,
    pick_display_period,
    add_months,
    month_key,
)
from app.services.payments import public_summary_text, summary_for_period, summary_text_for_chat
from app.services.settings_service import set_setting
from conftest import prepare_db


def test_period_meta_and_ensure_periods(settings):
    prepare_db(settings, owners=("A", "B"))
    db = new_session()
    try:
        # В prepare_db уже есть 2027-01; создаём период с нуля для проверки метаданных.
        meta = period_meta(2027, 1, 15, 25)
        assert meta["code"] == "2027-01"
        assert meta["title"] == "Январь 2027"
        assert meta["payment_for"] == "декабрь 2026"
        assert meta["due_date"] == date(2027, 1, 15)
        assert meta["opens_at"] == date(2026, 12, 25)
        assert meta["due_date"] == date(2027, 1, 15)
        assert add_months(2026, 12, 1) == (2027, 1)
        assert add_months(2027, 1, -1) == (2026, 12)
        assert month_key(2027, 1) == "2027-01"

        set_setting(db, "first_period", "2027-03")
        db.query(Payment).delete()
        db.query(Period).delete()
        db.commit()

        created = ensure_periods(db, today=date(2027, 3, 2))
        codes = [p.code for p in created]
        assert codes == ["2027-03", "2027-04"]
        march = db.scalar(select(Period).where(Period.code == "2027-03"))
        april = db.scalar(select(Period).where(Period.code == "2027-04"))
        assert march.title == "Март 2027" and march.payment_for == "февраль 2027"
        assert march.opens_at == date(2027, 2, 25) and march.due_date == date(2027, 3, 15)
        assert april.opens_at == date(2027, 3, 25) and april.due_date == date(2027, 4, 15)
        assert len(march.payments) == 2
        assert len(april.payments) == 2
        assert period_label(march) == "Март 2027 (за февраль 2027)"
        assert format_date_ru(march.due_date) == "15.03.2027"

        # Повторный вызов не дублирует периоды и строки.
        again = ensure_periods(db, today=date(2027, 3, 2))
        assert again == []
        assert db.query(Payment).filter(Payment.period_id == march.id).count() == 2
    finally:
        db.close()


def test_summary_and_texts(settings):
    data = prepare_db(settings, owners=("Иванов", "Петров", "Сидорова", "Орлов"))
    db = new_session()
    try:
        period = db.get(Period, data["period_id"])
        payments = list(
            db.scalars(select(Payment).where(Payment.period_id == period.id).order_by(Payment.id)).all()
        )
        payments[0].status = STATUS_DATA_RECEIVED
        payments[1].status = STATUS_CONFIRMED
        payments[1].amount = Decimal("1250.50")
        payments[2].status = STATUS_REJECTED
        payments[2].admin_comment = "Не видно сумму"
        payments[3].status = STATUS_EXEMPT
        db.commit()

        s = summary_for_period(db, period.id)
        assert (s.total, s.exempt, s.total_due) == (4, 1, 3)
        assert (s.confirmed, s.on_review, s.submitted) == (1, 1, 2)
        assert (s.pending, s.rejected, s.not_submitted) == (0, 1, 1)
        assert s.percent == 67
        assert s.amount_confirmed == Decimal("1250.50")

        public = public_summary_text(period, s, date(2027, 1, 10))
        assert "Сдали данные: 2 из 3" in public
        assert "Подтверждено: 1 · На проверке: 1" in public
        assert "Не сдали: 1" in public
        assert "Освобождено: 1" in public
        assert "Иванов" not in public and "1250" not in public
        chat = summary_text_for_chat(period, s, date(2027, 1, 10))
        assert "сдали 2 из 3" in chat and "не сдали 1" in chat and "освобождено 1" in chat
    finally:
        db.close()


def test_pick_display_period(settings):
    data = prepare_db(
        settings,
        owners=("A",),
        extra_period={
            "code": "2027-02",
            "title": "Февраль 2027",
            "payment_for": "январь 2027",
            "opens_at": date(2027, 1, 25),
            "due_date": date(2027, 2, 15),
        },
    )
    db = new_session()
    try:
        jan = db.get(Period, data["period_id"])
        feb = db.get(Period, data["extra_period_id"])
        assert pick_display_period(db, date(2026, 12, 24)).id == jan.id  # раньше открытия — показываем будущий
        assert pick_display_period(db, date(2026, 12, 25)).id == jan.id
        assert pick_display_period(db, date(2027, 1, 20)).id == jan.id  # февраль ещё не открыт
        assert pick_display_period(db, date(2027, 1, 25)).id == feb.id
        assert pick_display_period(db, date(2027, 3, 1)).id == feb.id  # оба просрочены — последний
    finally:
        db.close()


def test_parse_amount():
    assert admin_actions.parse_amount("") == (True, None)
    assert admin_actions.parse_amount("1 250,50") == (True, Decimal("1250.50"))
    assert admin_actions.parse_amount("1250") == (True, Decimal("1250.00"))
    assert admin_actions.parse_amount("1250.555")[0] is False
    assert admin_actions.parse_amount("-5")[0] is False
    assert admin_actions.parse_amount("abc")[0] is False
