from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import utcnow
from .max_client import MaxApiError, MaxClient, build_max_client
from .settings_service import get_setting, set_setting

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    {"name": "start", "description": "Открыть главное меню"},
    {"name": "pay", "description": "Сдать чек и показания"},
    {"name": "payments", "description": "Данные о платежах"},
    {"name": "requisites", "description": "Реквизиты и постоянный QR"},
    {"name": "summary", "description": "Общая сводка по дому"},
    {"name": "help", "description": "Помощь"},
]

WEBHOOK_UPDATE_TYPES = [
    "bot_started",
    "message_created",
    "message_callback",
    "bot_stopped",
    "dialog_removed",
]


@dataclass
class BootstrapResult:
    ok: bool
    steps: list[str]
    error: str = ""


def bootstrap_max(db: Session, settings: Settings, client: MaxClient | None = None) -> BootstrapResult:
    """Получает данные бота, ставит команды и регистрирует вебхук."""
    client = client or build_max_client(settings)
    steps: list[str] = []
    if client is None:
        return BootstrapResult(False, steps, "MAX_BOT_TOKEN не настроен")

    try:
        me = client.get_me()
        user_id = me.get("user_id")
        username = (me.get("username") or "").lstrip("@")
        if username:
            set_setting(db, "bot_username", username)
            steps.append(f"username: @{username}")
        if user_id:
            set_setting(db, "max_bot_user_id", str(user_id))
            steps.append(f"user_id: {user_id}")
    except MaxApiError as exc:
        db.rollback()
        return BootstrapResult(False, steps, f"GET /me: {exc}")

    try:
        client.set_commands(BOT_COMMANDS)
        steps.append("команды обновлены")
    except MaxApiError as exc:
        steps.append(f"команды не обновлены: {exc}")

    base_url = settings.normalized_base_url
    if base_url.startswith("https://"):
        try:
            response = client.register_webhook(
                f"{base_url}/webhook/max", settings.max_webhook_secret, WEBHOOK_UPDATE_TYPES
            )
            if response.get("success") is False:
                raise MaxApiError(200, "webhook_failed", str(response))
            set_setting(db, "webhook_registered_at", utcnow().isoformat(timespec="seconds"))
            steps.append(f"вебхук: {base_url}/webhook/max")
        except MaxApiError as exc:
            steps.append(f"вебхук не зарегистрирован: {exc}")
            db.commit()
            return BootstrapResult(False, steps, str(exc))
    else:
        steps.append("вебхук пропущен: PUBLIC_BASE_URL не HTTPS")

    db.commit()
    ok = any(s.startswith("вебхук:") for s in steps) or not base_url.startswith("https://")
    return BootstrapResult(ok, steps, "" if ok else "Вебхук не зарегистрирован")


def bot_username(db: Session) -> str:
    return get_setting(db, "bot_username", "").strip().lstrip("@")
