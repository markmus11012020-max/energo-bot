from __future__ import annotations

import logging
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import utcnow
from .settings_service import set_setting

logger = logging.getLogger(__name__)

DB_BACKUP_KEEP = 30
FILE_BACKUP_KEEP = 4


def _prune(directory: Path, pattern: str, keep: int) -> None:
    files = sorted(directory.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            logger.warning("Не удалось удалить старый бэкап %s", old)


def backup_database(db: Session, settings: Settings, local_day) -> Path | None:
    """Ежедневная копия SQLite через online backup API. Возвращает путь к файлу или None."""
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    source_path = Path(url.database).expanduser().resolve()
    if not source_path.exists():
        return None
    dest_dir = settings.backup_dir / "db"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"energo-{local_day:%Y%m%d}.sqlite3"
    if dest_path.exists():
        return None
    tmp_path = dest_path.with_suffix(".tmp")
    try:
        src = sqlite3.connect(str(source_path), timeout=30)
        dst = sqlite3.connect(str(tmp_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        tmp_path.replace(dest_path)
    except Exception:
        logger.exception("Ошибка резервного копирования базы")
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    _prune(dest_dir, "energo-*.sqlite3", DB_BACKUP_KEEP)
    set_setting(db, "last_backup_at", utcnow().isoformat(timespec="seconds"))
    db.commit()
    logger.info("Создан бэкап базы: %s", dest_path)
    return dest_path


def backup_files_archive(settings: Settings, local_day) -> Path | None:
    """Недельный архив загруженных чеков и показаний."""
    files_dir = settings.files_dir
    if not files_dir.exists():
        return None
    actual_files = [p for p in files_dir.rglob("*") if p.is_file()]
    if not actual_files:
        return None
    dest_dir = settings.backup_dir / "files"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"files-{local_day:%Y%m%d}.zip"
    if dest_path.exists():
        return None
    tmp_path = dest_path.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            for path in actual_files:
                zf.write(path, arcname=str(path.relative_to(files_dir)).replace("\\", "/"))
        tmp_path.replace(dest_path)
    except Exception:
        logger.exception("Ошибка архивирования файлов")
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    _prune(dest_dir, "files-*.zip", FILE_BACKUP_KEEP)
    logger.info("Создан архив файлов: %s", dest_path)
    return dest_path


def maybe_run_scheduled_backups(db: Session, settings: Settings, now_local: datetime) -> None:
    """Вызывается из тика планировщика. Бэкапы делаются после 03:30 по локальному времени."""
    if (now_local.hour, now_local.minute) < (3, 30):
        return
    backup_database(db, settings, now_local.date())
    if now_local.weekday() == 6:  # воскресенье
        backup_files_archive(settings, now_local.date())


def ensure_storage_dirs(settings: Settings) -> None:
    for path in (settings.data_dir, settings.files_dir, settings.backup_dir, settings.backup_dir / "db", settings.backup_dir / "files"):
        Path(path).mkdir(parents=True, exist_ok=True)
