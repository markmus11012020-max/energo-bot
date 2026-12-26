from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.constants import STATUS_CONFIRMED, STATUS_DATA_RECEIVED, STATUS_UNDERPAID, SUB_KIND_SUBMISSION
from app.db import new_session
from app.main import create_app
from app.models import (
    HistoryEntry,
    HistoryMonth,
    ImportIssue,
    Meter,
    MeterReading,
    Owner,
    Payment,
    Period,
    Submission,
)
from app.services import billing
from app.services import requisites as requisites_service
from conftest import prepare_db
from test_billing import make_test_workbook_bytes


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "CSRF token not found"
    return m.group(1)


def _login(client: TestClient) -> None:
    response = client.post(
        "/admin/login",
        data={"username": "admin", "password": "testpass123"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_qr_payload_contains_requisites_and_no_sum(settings):
    from app.services.settings_service import ensure_default_settings
    from app.db import init_db, new_session

    init_db(settings.database_url)
    db = new_session()
    try:
        ensure_default_settings(db)
        db.commit()
        req = requisites_service.get_requisites(db)
        payload = requisites_service.qr_payload(req)
        assert payload.startswith("ST00012|")
        assert 'Name=Самарское отделение ПАО "Самараэнерго"' in payload
        assert "PersonalAcc=40702810454110106335" in payload
        assert "BankName=ПОВОЛЖСКИЙ БАНК ПАО СБЕРБАНК" in payload
        assert "BIC=043601607" in payload
        assert "CorrespAcc=30101810200000000607" in payload
        assert "PayeeINN=6315222985" in payload
        assert "KPP=631645001" in payload
        assert "Purpose=Оплата электроэнергии по договору 20-8920Э. Номер счётчика 35410868" in payload
        assert "LastName=Юренков" in payload
        assert "FirstName=Денис" in payload
        assert "MiddleName=Викторович" in payload
        assert "PayerAddress=Самарская обл., г. Самара, Железнодорожный район, ул. Тухачевского, д. 80, нежил помещение (офисы)" in payload
        assert "Sum=" not in payload and "|Sum" not in payload
        png = requisites_service.qr_png_bytes(req)
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 500
        errors = requisites_service.validate_requisites(req)
        assert errors == []
    finally:
        db.close()


def test_new_admin_pages_qr_tariff_readings_and_review(settings):
    data = prepare_db(settings, owners=("Иванов Иван", "Петров Пётр"), admin_user_id=9001)
    period_id = data["period_id"]
    owner1, owner2 = data["owner_ids"]

    # Готовим период/платежи и спорное показание для очереди проверки.
    db = new_session()
    try:
        period = db.get(Period, period_id)
        period.tariff = Decimal("15.95")
        period.mop = Decimal("400.00")
        billing.recalc_all_payments(db)
        db.commit()
        payment1 = db.scalar(select(Payment).where(Payment.owner_id == owner1, Payment.period_id == period_id))
        payment2 = db.scalar(select(Payment).where(Payment.owner_id == owner2, Payment.period_id == period_id))
        meter1 = db.scalar(select(Meter).where(Meter.owner_id == owner1).order_by(Meter.id))
        sub = Submission(
            payment_id=payment1.id,
            attempt_no=1,
            kind=SUB_KIND_SUBMISSION,
            status="received",
            is_current=True,
            amount_declared=Decimal("1995.00"),
            submitted_at=datetime(2026, 12, 26),
        )
        db.add(sub)
        db.flush()
        db.add(
            MeterReading(
                submission_id=sub.id,
                payment_id=payment1.id,
                meter_id=meter1.id,
                previous_reading=Decimal("1000.00"),
                current_reading=Decimal("900.00"),
            )
        )
        billing.recalc_payment(db, payment1.id, commit=True)
        p1_id, p2_id, meter1_id = payment1.id, payment2.id, meter1.id
        issue = ImportIssue(
            source="excel",
            issue_type="cell_error",
            period_code="2026-12",
            owner_id=owner1,
            owner_label="Иванов Иван",
            source_sheet="2026",
            source_row=10,
            field="now",
            raw_value='"?"',
            message="Ошибка в данных за Декабрь 2026: Показание «стало»='?'",
        )
        db.add(issue)
        month = HistoryMonth(code="2026-12", year=2026, month=12, title="Декабрь 2026", sheet_name="2026", block_row=2)
        db.add(month)
        db.flush()
        db.add(
            HistoryEntry(
                month_id=month.id,
                owner_id=owner1,
                slot=1,
                source_row=3,
                owner_label="Иван",
                charged=Decimal("1995.00"),
                paid=Decimal("2000.00"),
                details_json='[{"premise":"samaravideo","prev":"1000","now":"1100","consumption":"100","tariff":"15.95","mop":"400","total":"1995","paid":"2000"}]',
            )
        )
        db.commit()
        assert db.get(Payment, p1_id).status == STATUS_DATA_RECEIVED
        issue_id = issue.id
        month_id = month.id
    finally:
        db.close()

    app = create_app(settings)
    with TestClient(app, base_url="https://testserver") as client:
        _login(client)
        r = client.get("/admin")
        assert r.status_code == 200
        assert "Тариф и МОП" in r.text and "Тариф," in r.text
        assert "Требует внимания" in r.text and "Открыть очередь проверки" in r.text
        csrf = _csrf(r.text)

        # Очередь проверки: платеж на проверке и замечание импорта.
        r = client.get("/admin/review")
        assert r.status_code == 200 and "Очередь проверки" in r.text
        assert "Иванов Иван" in r.text and "ниже предыдущего" in r.text
        assert "Ошибка в ячейках" in r.text and "Ошибка в данных за Декабрь 2026" in r.text

        # История и замечания.
        r = client.get(f"/admin/history?month_id={month_id}")
        assert r.status_code == 200 and "Декабрь 2026" in r.text and "Иван" in r.text and "2 000 ₽" in r.text
        r = client.get("/admin/import")
        assert r.status_code == 200 and "Импорт истории из Excel" in r.text

        # Деталь платежа: расшифровка, версии и форма исправления показаний.
        r = client.get(f"/admin/payments/{p1_id}")
        assert r.status_code == 200
        assert "Попытки сдачи (версии)" in r.text and "Показания текущей версии" in r.text
        assert "Показание: 1000.00 → 900.00" in r.text
        csrf = _csrf(r.text)
        r = client.post(
            f"/admin/payments/{p1_id}/readings",
            data={"csrf_token": csrf, f"current_{meter1_id}": "1100"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            p1 = db.get(Payment, p1_id)
            assert p1.status == STATUS_CONFIRMED
            assert p1.charge == Decimal("1995.00") and p1.paid_total == Decimal("1995.00")
            reading = db.scalar(select(MeterReading).where(MeterReading.payment_id == p1_id))
            assert reading.current_reading == Decimal("1100.00") and reading.is_manual is True
            assert reading.check_result == "admin"
        finally:
            db.close()

        r = client.get(f"/admin/owners/{owner1}/readings")
        assert r.status_code == 200
        assert "Последние сданные показания" in r.text and "Все сданные показания" in r.text
        assert "1000.00 → 1100.00" in r.text and "Расход" in r.text
        assert f"/admin/payments/{p1_id}" in r.text
        r = client.get("/admin/owners")
        assert r.status_code == 200
        assert f"/admin/owners/{owner1}/readings" in r.text and "Последние сданные показания" in r.text
        assert "1100.00" in r.text and "база Excel" in r.text
        r = client.get(f"/admin?period_id={period_id}")
        assert "Справочно последние сданные:" in r.text

        # Тариф и МОП: заметное поле на сводке, пересчёт всех платежей.
        r = client.post(
            f"/admin/periods/{period_id}/tariff",
            data={"csrf_token": csrf, "tariff": "20", "mop": "500"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            period = db.get(Period, period_id)
            assert period.tariff == Decimal("20.0000") and period.mop == Decimal("500.00")
            p1 = db.get(Payment, p1_id)
            p2 = db.get(Payment, p2_id)
            assert p1.charge == Decimal("2500.00")  # 100×20+500
            assert p1.status == STATUS_UNDERPAID  # 1995 < 2500 - 25
            assert p2.charge == Decimal("500.00") and p2.due_total == Decimal("500.00")
        finally:
            db.close()
        r = client.get(f"/admin?period_id={period_id}")
        assert "2500" in r.text or "2 500" in r.text

        # Карточка собственника: баланс, счётчики, смена базового показания.
        r = client.get(f"/admin/owners/{owner1}")
        assert r.status_code == 200 and "расчётный баланс на 01.01.2027" in r.text and "Счётчики и базовые показания" in r.text
        assert "только для сверки" in r.text.lower() or "не влияет" in r.text.lower()
        csrf = _csrf(r.text)
        r = client.post(
            f"/admin/owners/{owner1}/meters/{meter1_id}",
            data={"csrf_token": csrf, "name": "основной", "base_reading": "1200", "base_consumption": "100", "is_active": "1"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            assert db.get(Meter, meter1_id).base_reading == Decimal("1200.00")
            # Базовое показание выше текущего 1100 → показание снова уходит на проверку.
            assert db.get(Payment, p1_id).status == STATUS_DATA_RECEIVED
        finally:
            db.close()

        # Закрытие замечания импорта.
        r = client.post(
            f"/admin/review/issues/{issue_id}",
            data={"csrf_token": csrf, "resolution": "Проверено вручную", "action": "resolve"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            issue = db.get(ImportIssue, issue_id)
            assert issue.status == "resolved" and issue.resolution == "Проверено вручную"
        finally:
            db.close()

        # Публичный QR: страница и PNG.
        r = client.get("/qr.png")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/png")
        assert r.content.startswith(b"\x89PNG\r\n\x1a\n")
        r = client.get("/qr")
        assert r.status_code == 200
        assert "Постоянный QR-код" in r.text and "40702810454110106335" in r.text
        assert "20-8920Э" in r.text and "Юренков Денис Викторович" in r.text and "(офисы)" in r.text

        # Страница реквизитов: предпросмотр QR и payload без суммы.
        r = client.get("/admin/requisites")
        assert r.status_code == 200 and "Реквизиты и постоянный QR" in r.text
        assert "631645001" in r.text and "ST00012|" in r.text and "Sum=" not in r.text
        csrf = _csrf(r.text)
        bad = {
            "csrf_token": csrf,
            "recipient": 'Самарское отделение ПАО "Самараэнерго"',
            "inn": "6315222985",
            "kpp": "631645001",
            "account": "123",
            "bank_name": "ПОВОЛЖСКИЙ БАНК ПАО СБЕРБАНК",
            "bic": "043601607",
            "corr_account": "30101810200000000607",
            "contract": "20-8920Э",
            "payer_name": "Юренков Денис Викторович",
            "payer_address": "Самарская обл., г. Самара, Железнодорожный район, ул. Тухачевского, д. 80, нежил помещение (офисы)",
            "meter_number": "35410868",
        }
        r = client.post("/admin/requisites", data=bad, follow_redirects=False)
        assert r.status_code == 303 and "err=" in r.headers["location"]

        # Экспорт CSV содержит новые поля расчёта.
        r = client.get(f"/admin/export.csv?period_id={period_id}")
        assert r.status_code == 200
        text = r.content.decode("utf-8-sig")
        assert "Тариф, руб./кВт·ч" in text and "Баланс на конец, руб." in text
        assert "На проверке" in text


def test_admin_import_upload_and_history_pages(settings):
    app = create_app(settings)
    data = make_test_workbook_bytes()
    with TestClient(app, base_url="https://testserver") as client:
        _login(client)
        r = client.get("/admin/import")
        assert r.status_code == 200 and "Импорт истории из Excel" in r.text
        csrf = _csrf(r.text)
        r = client.post(
            "/admin/import",
            data={"csrf_token": csrf},
            files={"file": ("energo.xlsx", data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"] or "err=" not in r.headers["location"]

        db = new_session()
        try:
            owners = list(db.scalars(select(Owner)).all())
            assert len(owners) == 15
            target = next(o for o in owners if o.source_key == "final:9")
            assert target.is_admin and target.is_payer
            yurenkov = next(o for o in owners if o.source_key == "final:14")
            assert yurenkov.full_name == "Юренков Денис Викторович"
            assert not yurenkov.is_admin and yurenkov.max_user_id is None
            assert not any(o.full_name == "Администратор" for o in owners)
            period = db.scalar(select(Period).where(Period.code == "2027-01"))
            assert period.tariff == Decimal("15.9500") and period.mop == Decimal("400.00")
            assert len(list(db.scalars(select(Payment).where(Payment.period_id == period.id)).all())) == 15
            month = db.scalar(select(HistoryMonth).where(HistoryMonth.code == "2026-12"))
            assert month is not None
            month_id = month.id
        finally:
            db.close()

        r = client.get("/admin/history")
        assert r.status_code == 200 and "Декабрь 2026" in r.text
        r = client.get(f"/admin/history?month_id={month_id}")
        assert r.status_code == 200 and "Плательщик 2" in r.text and "Ошибка в данных" in r.text
        r = client.get("/admin/review")
        assert r.status_code == 200 and "Ошибка в ячейках" in r.text and "Нет базового показания" in r.text

        # Неверный файл не ломает страницу.
        r = client.get("/admin/import")
        csrf = _csrf(r.text)
        r = client.post(
            "/admin/import",
            data={"csrf_token": csrf},
            files={"file": ("bad.xlsx", b"not an excel", "application/octet-stream")},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "err=" in r.headers["location"]
