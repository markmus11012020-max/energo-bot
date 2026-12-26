from __future__ import annotations

import zipfile
from datetime import date

from sqlalchemy import select

from app.constants import (
    KIND_DEBT,
    KIND_GENERAL_5,
    KIND_GENERAL_10,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_EXEMPT,
)
from app.db import new_session
from app.models import NotificationLog, Payment
from app.services.backups import backup_database, backup_files_archive
from app.services.reminders import run_scheduler_tick
from app.services.settings_service import set_setting
from conftest import msk_dt, prepare_db


def _tick(now, settings, fake, run_backups=False):
    db = new_session()
    try:
        result = run_scheduler_tick(db, now, fake, settings, send_delay=0, run_backups=run_backups)
        db.commit()
        return result
    finally:
        db.close()


def _set_status(owner_id: int, period_id: int, status: str, amount=None):
    db = new_session()
    try:
        payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == period_id))
        payment.status = status
        if amount is not None:
            payment.amount = amount
        db.commit()
    finally:
        db.close()


def test_general_reminders_schedule_and_dedup(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров", "Сидорова"), admin_user_id=None)
    period_id = data["period_id"]
    owners = data["owner_ids"]

    # До 10:00 ничего не отправляется.
    _tick(msk_dt(2027, 1, 5, 9, 59), settings, fake_max)
    assert fake_max.messages == []

    # 5 января 10:00 — всем трём, пока никто не сдал.
    result = _tick(msk_dt(2027, 1, 5, 10, 0), settings, fake_max)
    assert result["general"] == 3
    assert len(fake_max.messages) == 3
    first_text = fake_max.messages[0]["text"]
    assert "Напоминаем" in first_text and "до 15.01.2027" in first_text and "декабрь 2026" in first_text
    assert "По дому пока никто не сдал данные (0 из 3)." in first_text
    assert fake_max.messages[0]["user_id"] == 1001
    assert any(b.get("payload") == "menu:pay" for row in fake_max.messages[0]["buttons"] for b in row)

    # Повторный тик в тот же день не дублирует.
    _tick(msk_dt(2027, 1, 5, 10, 5), settings, fake_max)
    assert len(fake_max.messages) == 3

    # Один собственник сдал данные — 10 января он напоминание не получает.
    _set_status(owners[0], period_id, STATUS_DATA_RECEIVED)
    _tick(msk_dt(2027, 1, 10, 9, 0), settings, fake_max)
    assert len(fake_max.messages) == 3
    result = _tick(msk_dt(2027, 1, 10, 10, 0), settings, fake_max)
    assert result["general"] == 2
    assert len(fake_max.messages) == 5
    assert {m["user_id"] for m in fake_max.messages[3:]} == {1002, 1003}
    text_10 = fake_max.messages[-1]["text"]
    assert "осталось 5 дней" in text_10 and "По дому уже сдали 1 из 3." in text_10
    _tick(msk_dt(2027, 1, 10, 11, 0), settings, fake_max)
    assert len(fake_max.messages) == 5

    db = new_session()
    try:
        logs = list(db.scalars(select(NotificationLog).order_by(NotificationLog.id)).all())
        assert [log.kind for log in logs].count(KIND_GENERAL_5) == 3
        assert [log.kind for log in logs].count(KIND_GENERAL_10) == 2
        assert all(log.dedup_key for log in logs)
        assert all(log.status == "sent" for log in logs)
    finally:
        db.close()


def test_debt_reminders_every_three_days_and_stop(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров", "Сидорова"), admin_user_id=None)
    period_id = data["period_id"]
    owners = data["owner_ids"]
    _set_status(owners[0], period_id, STATUS_DATA_RECEIVED)

    # До срока оплаты и в день срока (15-е) должникам ничего не отправляется.
    _tick(msk_dt(2027, 1, 14, 10, 0), settings, fake_max)
    _tick(msk_dt(2027, 1, 15, 10, 0), settings, fake_max)
    assert fake_max.messages == []

    # 16-го в 10:00 — первые ЛС двоим должникам.
    result = _tick(msk_dt(2027, 1, 16, 10, 0), settings, fake_max)
    assert result["debt"] == 2
    assert len(fake_max.messages) == 2
    assert {m["user_id"] for m in fake_max.messages} == {1002, 1003}
    debt_text = fake_max.messages[0]["text"]
    assert "Здравствуйте, Петров!" in debt_text
    assert "Январь 2027 (за декабрь 2026) — не сдано" in debt_text
    assert any(b.get("payload") == "menu:pay" for row in fake_max.messages[0]["buttons"] for b in row)

    # Повторный тик и 18-е (прошло 2 дня) — без новых сообщений.
    _tick(msk_dt(2027, 1, 16, 10, 30), settings, fake_max)
    _tick(msk_dt(2027, 1, 18, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 2

    # 19-го (прошло 3 дня) — ещё по одному сообщению каждому должнику.
    result = _tick(msk_dt(2027, 1, 19, 10, 0), settings, fake_max)
    assert result["debt"] == 2
    assert len(fake_max.messages) == 4
    _tick(msk_dt(2027, 1, 20, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 4

    # Один подтвердил оплату — 22-го сообщение получает только второй.
    _set_status(owners[1], period_id, STATUS_CONFIRMED, amount="1200.00")
    result = _tick(msk_dt(2027, 1, 22, 10, 0), settings, fake_max)
    assert result["debt"] == 1
    assert fake_max.messages[-1]["user_id"] == 1003
    assert "Петров" not in fake_max.messages[-1]["text"]

    db = new_session()
    try:
        logs = list(db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_DEBT)).all())
        assert len(logs) == 5 and all(log.status == "sent" for log in logs)
    finally:
        db.close()


def test_underpaid_payment_gets_no_reminders(settings, fake_max):
    from app.constants import STATUS_UNDERPAID

    data = prepare_db(settings, owners=("Иванов", "Петров"), admin_user_id=None)
    period_id = data["period_id"]
    owners = data["owner_ids"]
    _set_status(owners[0], period_id, STATUS_UNDERPAID, amount="1000.00")

    # 5 и 10 января: недоплативший напоминаний не получает, второй — получает.
    result = _tick(msk_dt(2027, 1, 5, 10, 0), settings, fake_max)
    assert result["general"] == 1 and {m["user_id"] for m in fake_max.messages} == {1002}
    fake_max.messages.clear()
    result = _tick(msk_dt(2027, 1, 10, 10, 0), settings, fake_max)
    assert result["general"] == 1 and {m["user_id"] for m in fake_max.messages} == {1002}
    fake_max.messages.clear()
    # 16, 19, 22 января: долг только у второго, по недоплате напоминаний нет.
    for day in (16, 19, 22):
        result = _tick(msk_dt(2027, 1, day, 10, 0), settings, fake_max)
        assert result["debt"] == 1
        assert {m["user_id"] for m in fake_max.messages[-1:]} == {1002}
    _tick(msk_dt(2027, 1, 25, 10, 0), settings, fake_max)
    db = new_session()
    try:
        sent_to_first = db.scalars(
            select(NotificationLog).where(NotificationLog.owner_id == owners[0], NotificationLog.status == "sent")
        ).all()
        assert sent_to_first == []
    finally:
        db.close()


def test_debt_reminder_combines_overdue_periods(settings, fake_max):
    data = prepare_db(
        settings,
        owners=("Иванов", "Петров"),
        admin_user_id=None,
        extra_period={
            "code": "2027-02",
            "title": "Февраль 2027",
            "payment_for": "январь 2027",
            "opens_at": date(2027, 1, 25),
            "due_date": date(2027, 2, 15),
        },
    )
    # 16 января — по одному сообщению с январским долгом.
    _tick(msk_dt(2027, 1, 16, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 2
    assert "Февраль 2027" not in fake_max.messages[0]["text"]

    # 16 февраля — одно сообщение на собственника, где перечислены оба просроченных периода.
    fake_max.messages.clear()
    result = _tick(msk_dt(2027, 2, 16, 10, 0), settings, fake_max)
    assert result["debt"] == 2
    assert len(fake_max.messages) == 2
    text = fake_max.messages[0]["text"]
    assert "Январь 2027 (за декабрь 2026) — не сдано" in text
    assert "Февраль 2027 (за январь 2027) — не сдано" in text
    assert text.count("•") == 2


def test_general_to_all_and_exempt_and_progress_toggle(settings, fake_max):
    data = prepare_db(settings, owners=("Иванов", "Петров"), admin_user_id=None)
    owners = data["owner_ids"]
    period_id = data["period_id"]
    _set_status(owners[0], period_id, STATUS_CONFIRMED, amount="1000.00")
    _set_status(owners[1], period_id, STATUS_EXEMPT)
    db = new_session()
    try:
        set_setting(db, "general_to_all", "1")
        set_setting(db, "reminder_show_progress", "0")
        db.commit()
    finally:
        db.close()
    # 5-го: подтверждённый получает (general_to_all), освобождённый — нет.
    _tick(msk_dt(2027, 1, 5, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 1 and fake_max.messages[0]["user_id"] == 1001
    assert "По дому" not in fake_max.messages[0]["text"]
    # 10-го: та же логика.
    _tick(msk_dt(2027, 1, 10, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 2
    # 16-го: долгов нет — все статусы финальные.
    _tick(msk_dt(2027, 1, 16, 10, 0), settings, fake_max)
    assert len(fake_max.messages) == 2


def test_reminder_tick_without_token_does_not_log(settings):
    prepare_db(settings, owners=("Иванов",), admin_user_id=None)
    result = _tick(msk_dt(2027, 1, 5, 10, 0), settings, None)
    assert result["general"] == 0 and result["debt"] == 0
    db = new_session()
    try:
        assert db.scalar(select(NotificationLog)) is None
    finally:
        db.close()


def test_backup_database_and_files(settings):
    data = prepare_db(settings, owners=("Иванов",), admin_user_id=None)
    files_dir = settings.data_dir / "files" / "1"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "test.jpg").write_bytes(b"fake-image-bytes")
    db = new_session()
    try:
        first = backup_database(db, settings, date(2027, 1, 5))
        assert first is not None and first.exists() and first.stat().st_size > 0
        assert backup_database(db, settings, date(2027, 1, 5)) is None
        second = backup_database(db, settings, date(2027, 1, 6))
        assert second is not None and second.exists()
        # Проверяем, что копия читается как SQLite и содержит данные.
        import sqlite3

        con = sqlite3.connect(str(first))
        try:
            assert con.execute("select count(*) from owners").fetchone()[0] >= 1
        finally:
            con.close()
    finally:
        db.close()

    archive = backup_files_archive(settings, date(2027, 1, 10))
    assert archive is not None and archive.exists()
    with zipfile.ZipFile(archive) as zf:
        assert "1/test.jpg" in zf.namelist()
    assert backup_files_archive(settings, date(2027, 1, 10)) is None
