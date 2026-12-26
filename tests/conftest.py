from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.constants import STATUS_PENDING  # noqa: E402
from app.db import init_db, new_session  # noqa: E402
from app.models import AdminUser, Meter, Owner, Payment, Period  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services.backups import ensure_storage_dirs  # noqa: E402
from app.services.max_client import MaxApiError  # noqa: E402
from app.services.settings_service import ensure_default_settings, set_setting  # noqa: E402

MSK = ZoneInfo("Europe/Moscow")
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"test-jpeg-content" * 8
JPEG2_BYTES = b"\xff\xd8\xff\xe0" + b"test-jpeg-second" * 8
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"test-png-content" * 8
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n" + b"x" * 32


def msk_dt(year: int, month: int, day: int, hour: int = 10, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=MSK)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    base = replace(
        Settings(),
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        data_dir=tmp_path / "data",
        backup_dir=tmp_path / "backups",
        seed_placeholder_owners=0,
        admin_username="admin",
        admin_password="testpass123",
        max_bot_token="",
        max_webhook_secret="test_secret_123",
        public_base_url="https://energo.test",
        background_tasks_enabled=False,
        scheduler_enabled=False,
        max_bootstrap_enabled=False,
        secret_key="test-secret-key",
        ca_bundle_path=ROOT / "certs" / "russian_trusted_root_ca.pem",
    )
    return base


def prepare_db(
    settings: Settings,
    *,
    owners: tuple[str, ...] = ("Иванов Иван Иванович", "Петров Пётр Петрович", "Сидорова Анна Сергеевна"),
    period_code: str = "2027-01",
    title: str = "Январь 2027",
    payment_for: str = "декабрь 2026",
    opens_at: date = date(2026, 12, 1),
    due_date: date = date(2027, 1, 15),
    link_owners: bool = True,
    admin_user_id: int | None = 9001,
    extra_period: dict | None = None,
) -> dict[str, Any]:
    init_db(settings.database_url)
    ensure_storage_dirs(settings)
    db = new_session()
    try:
        ensure_default_settings(db)
        set_setting(db, "initial_seed_done", "1")
        set_setting(db, "first_period", period_code)
        set_setting(db, "bot_username", "test_bot")
        admin = AdminUser(username=settings.admin_username, password_hash=hash_password(settings.admin_password))
        db.add(admin)
        admin_owner = Owner(
            full_name="Администратор",
            unit="",
            is_payer=False,
            is_admin=True,
            invite_token="admin-invite-token",
            max_user_id=admin_user_id,
            linked_at=datetime(2026, 12, 1) if admin_user_id else None,
        )
        db.add(admin_owner)
        db.flush()
        periods: list[Period] = []
        payloads = [
            dict(code=period_code, title=title, payment_for=payment_for, opens_at=opens_at, due_date=due_date)
        ]
        if extra_period:
            payloads.append(extra_period)
        for payload in payloads:
            period = Period(
                code=payload["code"],
                title=payload["title"],
                payment_for=payload["payment_for"],
                opens_at=payload["opens_at"],
                due_date=payload["due_date"],
                status=payload.get("status", "open"),
            )
            db.add(period)
            db.flush()
            periods.append(period)
        owners_rows: list[Owner] = []
        for idx, full_name in enumerate(owners, start=1):
            owner = Owner(
                full_name=full_name,
                unit=f"кв. {idx}",
                share="1/16",
                is_payer=True,
                is_admin=False,
                invite_token=f"invite-token-{idx}",
                max_user_id=(1000 + idx) if link_owners else None,
                linked_at=datetime(2026, 12, 1) if link_owners else None,
            )
            db.add(owner)
            db.flush()
            owners_rows.append(owner)
            db.add(
                Meter(
                    owner_id=owner.id,
                    name="основной",
                    sort_order=0,
                    is_active=True,
                    base_reading=1000,
                    base_consumption=100,
                )
            )
            for period in periods:
                db.add(Payment(period_id=period.id, owner_id=owner.id, status=STATUS_PENDING))
        db.commit()
        return {
            "admin_owner_id": admin_owner.id,
            "admin_user_id": admin_user_id,
            "period_id": periods[0].id,
            "period_ids": [p.id for p in periods],
            "extra_period_id": periods[1].id if len(periods) > 1 else None,
            "owner_ids": [o.id for o in owners_rows],
            "owner_user_ids": [1000 + i for i in range(1, len(owners_rows) + 1)],
        }
    finally:
        db.close()


@pytest.fixture
def prepared(settings: Settings) -> dict[str, Any]:
    return prepare_db(settings)


class FakeMaxClient:
    """Подменяет MAX API: записывает исходящие сообщения и умеет отдавать файлы по URL."""

    def __init__(self) -> None:
        self.token = "fake-token"
        self.messages: list[dict[str, Any]] = []
        self.answer_callbacks: list[str] = []
        self.files: dict[str, tuple[bytes, str]] = {
            "https://files.test/receipt": (JPEG_BYTES, "image/jpeg"),
            "https://files.test/receipt.pdf": (PDF_BYTES, "application/pdf"),
            "https://files.test/meter": (PNG_BYTES, "image/png"),
            "https://files.test/meter2": (JPEG2_BYTES, "image/jpeg"),
        }
        self.fail_user_ids: set[int] = set()
        self._seq = 0

    def send_message(
        self, user_id: int, text: str, buttons=None, notify: bool = True, image_url: str | None = None
    ) -> dict[str, Any]:
        if user_id in self.fail_user_ids:
            raise MaxApiError(403, "chat.denied", "Bot was blocked by user")
        self._seq += 1
        message = {
            "user_id": user_id,
            "text": text,
            "buttons": buttons or [],
            "image_url": image_url,
            "mid": f"fake-mid-{self._seq}",
        }
        self.messages.append(message)
        return {"message": {"body": {"mid": message["mid"]}}}

    def answer_callback(self, callback_id: str, notification: str | None = None) -> dict[str, Any]:
        self.answer_callbacks.append(callback_id)
        return {"success": True}

    def download_url(self, url: str, max_bytes: int = 20 * 1024 * 1024) -> tuple[bytes, str]:
        if url not in self.files:
            raise MaxApiError(404, "not.found", "file not found")
        data, mime = self.files[url]
        return data, mime

    def close(self) -> None:
        pass


@pytest.fixture
def fake_max() -> FakeMaxClient:
    return FakeMaxClient()
