from __future__ import annotations

import re
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.constants import (
    KIND_REJECTED,
    STATUS_CONFIRMED,
    STATUS_DATA_RECEIVED,
    STATUS_REJECTED,
)
from app.db import new_session
from app.main import create_app
from app.models import (
    AuditLog,
    NotificationLog,
    Owner,
    Payment,
    Period,
    ProcessedUpdate,
    StoredFile,
    Submission,
)
from app.services.settings_service import get_setting
from conftest import FakeMaxClient, prepare_db


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "CSRF token not found in page"
    return m.group(1)


def _login(client: TestClient) -> None:
    response = client.post(
        "/admin/login",
        data={"username": "admin", "password": "testpass123"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin"


def test_auth_dashboard_payment_actions_export(settings):
    data = prepare_db(settings, owners=("Иванов Иван", "Петров Пётр"), admin_user_id=9001)
    period_id = data["period_id"]
    owner1, owner2 = data["owner_ids"]
    app = create_app(settings)

    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/healthz").json()["status"] == "ok"

        r = client.get("/admin", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login"
        r = client.get("/admin/login")
        assert r.status_code == 200 and "Вход в панель" in r.text

        r = client.post("/admin/login", data={"username": "admin", "password": "wrong"}, follow_redirects=False)
        assert r.status_code == 400 and "Неверный логин" in r.text

        _login(client)

        r = client.get(f"/admin?period_id={period_id}")
        assert r.status_code == 200
        assert "Сводка по оплате" in r.text and "Иванов Иван" in r.text and "Петров Пётр" in r.text
        assert "сдали 0 из 2" in r.text
        csrf = _csrf(r.text)

        # Фильтр по статусу.
        r = client.get(f"/admin?period_id={period_id}&status=confirmed")
        assert r.status_code == 200 and "Показано: 0 из 2" in r.text

        db = new_session()
        try:
            payment1 = db.scalar(select(Payment).where(Payment.owner_id == owner1, Payment.period_id == period_id))
            payment2 = db.scalar(select(Payment).where(Payment.owner_id == owner2, Payment.period_id == period_id))
            p1_id, p2_id = payment1.id, payment2.id
            payment2.status = STATUS_DATA_RECEIVED
            sub = Submission(payment_id=p2_id, attempt_no=1, status="received")
            db.add(sub)
            db.commit()
        finally:
            db.close()

        # Детальная страница и подтверждение с суммой.
        r = client.get(f"/admin/payments/{p1_id}")
        assert r.status_code == 200 and "Решение по оплате" in r.text and "Попытки сдачи" in r.text
        r = client.post(
            f"/admin/payments/{p1_id}/action",
            data={"csrf_token": "bad", "action": "confirm", "amount": "1500,50", "comment": "Проверено"},
            follow_redirects=False,
        )
        assert r.status_code == 400

        r = client.post(
            f"/admin/payments/{p1_id}/action",
            data={"csrf_token": csrf, "action": "confirm", "amount": "1 500,50", "comment": "Проверено по чеку"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            p1 = db.get(Payment, p1_id)
            assert p1.status == STATUS_CONFIRMED
            assert p1.amount == Decimal("1500.50")
            assert p1.admin_comment == "Проверено по чеку"
            assert p1.confirmed_at is not None
            assert db.scalar(select(AuditLog).where(AuditLog.action == "payment_confirmed")) is not None
        finally:
            db.close()
        r = client.get(f"/admin/payments/{p1_id}")
        assert "1 500,50 ₽" in r.text and "Подтверждено" in r.text

        # Отклонение без комментария не меняет статус.
        r = client.post(
            f"/admin/payments/{p2_id}/action",
            data={"csrf_token": csrf, "action": "reject", "amount": "", "comment": "   "},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "err=" in r.headers["location"]
        db = new_session()
        try:
            assert db.get(Payment, p2_id).status == STATUS_DATA_RECEIVED
        finally:
            db.close()

        # С фейковым MAX отклонение отправляет ЛС и пишет журнал.
        fake = FakeMaxClient()
        app.state.max_client = fake
        r = client.post(
            f"/admin/payments/{p2_id}/action",
            data={"csrf_token": csrf, "action": "reject", "amount": "0", "comment": "Не видно сумму чека"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            p2 = db.get(Payment, p2_id)
            assert p2.status == STATUS_REJECTED and p2.admin_comment == "Не видно сумму чека"
            logs = db.scalars(select(NotificationLog).where(NotificationLog.kind == KIND_REJECTED)).all()
            assert len(logs) == 1 and logs[0].owner_id == owner2 and logs[0].status == "sent"
            assert fake.messages and fake.messages[-1]["user_id"] == 1002
            assert "Не видно сумму чека" in fake.messages[-1]["text"]
        finally:
            db.close()

        # Некорректная сумма не применяется.
        r = client.post(
            f"/admin/payments/{p2_id}/action",
            data={"csrf_token": csrf, "action": "save", "amount": "abc", "comment": "x"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "err=" in r.headers["location"]
        db = new_session()
        try:
            assert db.get(Payment, p2_id).admin_comment == "Не видно сумму чека"
        finally:
            db.close()

        # Экспорт CSV.
        r = client.get(f"/admin/export.csv?period_id={period_id}")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"]
        assert r.content.startswith(b"\xef\xbb\xbf")
        text = r.content.decode("utf-8-sig")
        assert "Иванов Иван" in text and "Подтверждено" in text and "Отклонено" in text
        assert "1500,50" in text

        # Журнал и аудит.
        r = client.get("/admin/logs")
        assert r.status_code == 200 and "Отклонение данных" in r.text and "payment_rejected" in r.text

        r = client.get(f"/admin/payments/{p2_id}?ok={p2_id}")
        assert r.status_code == 200
        assert "Попытки сдачи" in r.text

        # Выход.
        r = client.post("/admin/logout", data={"csrf_token": csrf}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login"
        r = client.get("/admin", follow_redirects=False)
        assert r.status_code == 303


def test_owners_periods_settings_webhook(settings):
    data = prepare_db(settings, owners=("Иванов Иван",), admin_user_id=9001)
    period_id = data["period_id"]
    owner_id = data["owner_ids"][0]
    app = create_app(settings)

    with TestClient(app, base_url="https://testserver") as client:
        _login(client)
        r = client.get("/admin/owners")
        assert r.status_code == 200
        assert "https://max.ru/test_bot?start=invite-token-1" in r.text
        assert "Не привязан" not in r.text  # владелец привязан
        csrf = _csrf(r.text)

        # Создание собственника.
        r = client.post(
            "/admin/owners",
            data={
                "csrf_token": csrf,
                "full_name": "Новый Собственник",
                "unit": "кв. 99",
                "share": "1/16",
                "notes": "тест",
                "is_payer": "1",
            },
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            new_owner = db.scalar(select(Owner).where(Owner.full_name == "Новый Собственник"))
            assert new_owner is not None and new_owner.is_payer and not new_owner.is_admin
            assert new_owner.max_user_id is None and new_owner.invite_token
            new_owner_id = new_owner.id
            # Строки оплат созданы для текущего/будущего периода (2027-01).
            assert db.scalar(select(Payment).where(Payment.owner_id == new_owner.id, Payment.period_id == period_id)) is not None
        finally:
            db.close()

        # Редактирование и перевыпуск приглашения.
        r = client.get(f"/admin/owners/{new_owner_id}")
        assert r.status_code == 200 and "Новый Собственник" in r.text
        csrf = _csrf(r.text)
        r = client.post(
            f"/admin/owners/{new_owner_id}",
            data={"csrf_token": csrf, "full_name": "Новый Собственник 2", "unit": "кв. 100", "share": "", "notes": "", "is_payer": "1"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            updated = db.get(Owner, new_owner_id)
            assert updated.full_name == "Новый Собственник 2" and updated.unit == "кв. 100"
            old_token = updated.invite_token
        finally:
            db.close()
        r = client.get(f"/admin/owners/{new_owner_id}")
        csrf = _csrf(r.text)
        r = client.post(f"/admin/owners/{new_owner_id}/invite", data={"csrf_token": csrf}, follow_redirects=False)
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            refreshed = db.get(Owner, new_owner_id)
            assert refreshed.invite_token != old_token and refreshed.max_user_id is None
        finally:
            db.close()

        # Удаление карточки без истории разрешено.
        r = client.get(f"/admin/owners/{new_owner_id}")
        csrf = _csrf(r.text)
        r = client.post(f"/admin/owners/{new_owner_id}/delete", data={"csrf_token": csrf}, follow_redirects=False)
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            assert db.get(Owner, new_owner_id) is None
        finally:
            db.close()

        # Карточку с историей платежей удалить нельзя.
        db = new_session()
        try:
            existing_payment = db.scalar(
                select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == period_id)
            )
            existing_payment.status = STATUS_DATA_RECEIVED
            db.commit()
        finally:
            db.close()
        r = client.get(f"/admin/owners/{owner_id}")
        csrf = _csrf(r.text)
        assert f'action="/admin/owners/{owner_id}/delete"' not in r.text
        r = client.post(f"/admin/owners/{owner_id}/delete", data={"csrf_token": csrf}, follow_redirects=False)
        assert r.status_code == 303 and "err=" in r.headers["location"]

        # Периоды: ручное создание и закрытие/открытие.
        r = client.get("/admin/periods")
        assert r.status_code == 200 and "Январь 2027" in r.text
        csrf = _csrf(r.text)
        r = client.post("/admin/periods", data={"csrf_token": csrf, "code": "2027-03"}, follow_redirects=False)
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        r = client.post("/admin/periods", data={"csrf_token": csrf, "code": "2027-03"}, follow_redirects=False)
        assert r.status_code == 303 and "err=" in r.headers["location"]
        db = new_session()
        try:
            march = db.scalar(select(Period).where(Period.code == "2027-03"))
            assert march is not None and march.title == "Март 2027"
            assert march.opens_at.isoformat() == "2027-02-25" and march.due_date.isoformat() == "2027-03-15"
            march_id = march.id
        finally:
            db.close()
        r = client.post(f"/admin/periods/{march_id}/status", data={"csrf_token": csrf, "status": "closed"}, follow_redirects=False)
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            assert db.get(Period, march_id).status == "closed"
        finally:
            db.close()

        # Настройки: сохранение и валидация.
        r = client.get("/admin/settings")
        assert r.status_code == 200 and "Расписание и правила" in r.text
        csrf = _csrf(r.text)
        form = {
            "csrf_token": csrf,
            "timezone": "Europe/Moscow",
            "reminder_time": "11:30",
            "general_days": "5, 10",
            "debt_interval_days": "3",
            "due_day": "15",
            "open_day": "25",
            "first_period": "2027-01",
            "general_to_all": "1",
            "reminder_show_progress": "1",
            "admin_contact": "@admin",
            "tpl_general_5": "Напоминание 5: {due_date} {payment_for}",
            "tpl_general_10": "Напоминание 10: {due_date}",
            "tpl_debt": "Долг {name}: {periods}",
            "tpl_rejected": "Отклонено {period_label}: {comment}",
            "tpl_received": "Получено {period_label}",
        }
        r = client.post("/admin/settings", data=form, follow_redirects=False)
        assert r.status_code == 303 and "ok=" in r.headers["location"]
        db = new_session()
        try:
            assert get_setting(db, "reminder_time") == "11:30"
            assert get_setting(db, "general_to_all") == "1"
            assert get_setting(db, "admin_contact") == "@admin"
        finally:
            db.close()

        form_bad = dict(form)
        form_bad["reminder_time"] = "25:99"
        r = client.post("/admin/settings", data=form_bad, follow_redirects=False)
        assert r.status_code == 303 and "err=" in r.headers["location"]
        db = new_session()
        try:
            assert get_setting(db, "reminder_time") == "11:30"
        finally:
            db.close()

        # Смена пароля: неверный текущий, затем успешная.
        r = client.post(
            "/admin/change-password",
            data={"csrf_token": csrf, "current_password": "bad", "new_password": "newpass123", "confirm_password": "newpass123"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "err=" in r.headers["location"]
        r = client.post(
            "/admin/change-password",
            data={"csrf_token": csrf, "current_password": "testpass123", "new_password": "newpass123", "confirm_password": "newpass123"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "ok=" in r.headers["location"]

        # Вебхук: неверный секрет и дедупликация событий.
        bad = client.post("/webhook/max", content=b"{}", headers={"X-Max-Bot-Api-Secret": "wrong"})
        assert bad.status_code == 403
        body = (
            b'{"update_type":"bot_started","timestamp":1,"chat_id":5555,'
            b'"user":{"user_id":5555,"first_name":"X","is_bot":false},"payload":"bad-token"}'
        )
        good = client.post("/webhook/max", content=body, headers={"X-Max-Bot-Api-Secret": "test_secret_123"})
        assert good.status_code == 200 and good.json() == {"ok": True}
        again = client.post("/webhook/max", content=body, headers={"X-Max-Bot-Api-Secret": "test_secret_123"})
        assert again.status_code == 200
        bad_json = client.post("/webhook/max", content=b"not-json", headers={"X-Max-Bot-Api-Secret": "test_secret_123"})
        assert bad_json.status_code == 400
        db = new_session()
        try:
            rows = db.scalars(select(ProcessedUpdate)).all()
            assert len(rows) == 1 and rows[0].update_type == "bot_started" and rows[0].processed_at is None
        finally:
            db.close()


def test_protected_file_route(settings):
    data = prepare_db(settings, owners=("Иванов",), admin_user_id=9001)
    owner_id = data["owner_ids"][0]
    period_id = data["period_id"]
    # Создаём файл на диске и запись в БД.
    rel = f"{owner_id}/stored-test.jpg"
    target = settings.files_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\xff\xd8\xff\xe0test")
    db = new_session()
    try:
        payment = db.scalar(select(Payment).where(Payment.owner_id == owner_id, Payment.period_id == period_id))
        sub = Submission(payment_id=payment.id, attempt_no=1, status="received")
        db.add(sub)
        db.flush()
        stored = StoredFile(
            owner_id=owner_id,
            payment_id=payment.id,
            submission_id=sub.id,
            kind="receipt",
            original_name="receipt.jpg",
            stored_name=rel,
            mime="image/jpeg",
            size=target.stat().st_size,
            sha256="abc",
        )
        db.add(stored)
        db.commit()
        file_id = stored.id
    finally:
        db.close()

    app = create_app(settings)
    with TestClient(app, base_url="https://testserver") as client:
        r = client.get(f"/admin/files/{file_id}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login"
        _login(client)
        r = client.get(f"/admin/files/{file_id}")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/jpeg")
        assert r.content.startswith(b"\xff\xd8\xff")
        assert "inline" in r.headers.get("content-disposition", "")
        assert client.get("/admin/files/999999").status_code == 404
