from __future__ import annotations

import hashlib
import json
import logging
import traceback
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import utcnow
from ..db import new_session
from ..models import ProcessedUpdate
from .bot import process_update
from .max_client import MaxClient

logger = logging.getLogger(__name__)


def enqueue_update(db: Session, raw_body: bytes, update: dict[str, Any]) -> bool:
    """Сохраняет событие MAX для фоновой обработки. Возвращает True, если оно новое."""
    digest = hashlib.sha256(raw_body).hexdigest()
    existing = db.get(ProcessedUpdate, digest)
    if existing is not None:
        return False
    db.add(
        ProcessedUpdate(
            hash=digest,
            update_type=str(update.get("update_type") or ""),
            raw_json=raw_body.decode("utf-8", errors="replace"),
        )
    )
    db.flush()
    return True


def process_pending_updates(
    settings: Settings,
    max_client: MaxClient | None,
    *,
    limit: int = 50,
    download_func=None,
) -> int:
    """Обрабатывает накопленные события MAX (по одному, в порядке поступления)."""
    processed = 0
    while processed < limit:
        db = new_session()
        try:
            row = db.scalar(
                select(ProcessedUpdate)
                .where(ProcessedUpdate.processed_at.is_(None))
                .order_by(ProcessedUpdate.received_at)
                .limit(1)
            )
            if row is None:
                break
            digest = row.hash
            try:
                update = json.loads(row.raw_json)
                process_update(db, update, max_client, settings, download_func=download_func)
                row.processed_at = utcnow()
                row.error = ""
                db.commit()
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                processed += 1
                logger.exception("Ошибка обработки события MAX %s", digest)
                row = db.get(ProcessedUpdate, digest)
                if row is not None:
                    row.processed_at = utcnow()
                    row.error = (str(exc) + "\n" + traceback.format_exc(limit=4))[:4000]
                    db.commit()
                continue
            processed += 1
        finally:
            db.close()
    return processed
