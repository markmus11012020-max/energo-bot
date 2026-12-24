from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str = "Электроэнергия · учёт оплаты"
    public_base_url: str = "http://localhost:8000"
    secret_key: str = "dev-secret-change-me"
    database_url: str = "sqlite:///./data/energo.db"
    data_dir: Path = Path("./data")
    backup_dir: Path = Path("./backups")
    log_level: str = "INFO"
    scheduler_enabled: bool = True
    background_tasks_enabled: bool = True
    max_bootstrap_enabled: bool = True
    seed_placeholder_owners: int = 16
    ca_bundle_path: Path | None = Path("certs/russian_trusted_root_ca.pem")

    admin_username: str = "admin"
    admin_password: str = "admin"

    max_bot_token: str = ""
    max_api_base: str = "https://platform-api2.max.ru"
    max_webhook_secret: str = "change_me_webhook_secret"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def normalized_base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    @property
    def bot_configured(self) -> bool:
        return bool(self.max_bot_token.strip() and self.max_webhook_secret.strip())

    @classmethod
    def from_env(cls) -> "Settings":
        ca_raw = os.getenv("CA_BUNDLE_PATH", "certs/russian_trusted_root_ca.pem").strip()
        ca_path: Path | None = Path(ca_raw) if ca_raw else None
        if ca_path is not None and not ca_path.exists():
            # Путь по умолчанию может отсутствовать при запуске не из корня проекта.
            fallback = Path(__file__).resolve().parent.parent / "certs" / "russian_trusted_root_ca.pem"
            ca_path = fallback if fallback.exists() else None
        return cls(
            app_name=os.getenv("APP_NAME", cls.app_name),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
            secret_key=os.getenv("SECRET_KEY", "dev-secret-change-me"),
            database_url=os.getenv("DATABASE_URL", "sqlite:///./data/energo.db"),
            data_dir=Path(os.getenv("DATA_DIR", "./data")),
            backup_dir=Path(os.getenv("BACKUP_DIR", "./backups")),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            scheduler_enabled=_env_bool("SCHEDULER_ENABLED", True),
            background_tasks_enabled=_env_bool("BACKGROUND_TASKS_ENABLED", True),
            max_bootstrap_enabled=_env_bool("MAX_BOOTSTRAP_ENABLED", True),
            seed_placeholder_owners=_env_int("SEED_PLACEHOLDER_OWNERS", 16),
            ca_bundle_path=ca_path,
            admin_username=os.getenv("ADMIN_USERNAME", "admin").strip() or "admin",
            admin_password=os.getenv("ADMIN_PASSWORD", "admin"),
            max_bot_token=os.getenv("MAX_BOT_TOKEN", "").strip(),
            max_api_base=os.getenv("MAX_API_BASE", "https://platform-api2.max.ru").rstrip("/"),
            max_webhook_secret=os.getenv("MAX_WEBHOOK_SECRET", "change_me_webhook_secret").strip(),
        )
