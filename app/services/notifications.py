from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..constants import utcnow
from ..models import NotificationLog, Owner, Payment, Period
from .max_client import MaxApiError, MaxClient

logger = logging.getLogger(__name__)


def _extract_message_id(response: dict[str, Any] | None) -> str | None:
    if not isinstance(response, dict):
        return None
    message = response.get("message") or {}
    body = message.get("body") or {}
    mid = body.get("mid") or message.get("mid")
    return str(mid) if mid else None


def send_dm(
    db: Session,
    max_client: MaxClient | None,
    owner: Owner,
    text: str,
    kind: str,
    *,
    buttons: list[list[dict[str, Any]]] | None = None,
    payment: Payment | None = None,
    period: Period | None = None,
    dedup_key: str | None = None,
    created_at: datetime | None = None,
    image_url: str | None = None,
) -> NotificationLog:
    """Отправляет ЛС MAX и пишет запись в журнал. Не бросает исключения наружу, кроме ошибок БД."""
    if dedup_key:
        existing = db.scalar(select(NotificationLog).where(NotificationLog.dedup_key == dedup_key))
        if existing is not None:
            return existing

    log = NotificationLog(
        created_at=created_at or utcnow(),
        owner_id=owner.id,
        payment_id=payment.id if payment is not None else None,
        period_id=(period.id if period is not None else (payment.period_id if payment is not None else None)),
        kind=kind,
        channel="max_dm",
        status="failed",
        dedup_key=dedup_key,
        text=text,
    )
    if owner.max_user_id is None:
        log.error = "Собственник не привязал MAX"
        db.add(log)
        db.flush()
        return log
    if max_client is None or not max_client.token:
        log.error = "Токен бота MAX не настроен"
        db.add(log)
        db.flush()
        return log
    try:
        if image_url:
            response = max_client.send_message(owner.max_user_id, text, buttons=buttons, image_url=image_url)
        else:
            response = max_client.send_message(owner.max_user_id, text, buttons=buttons)
    except MaxApiError as exc:
        log.error = str(exc)
        if exc.status_code == 403:
            owner.dm_unavailable = True
            owner.dm_error = "Бот заблокирован или диалог недоступен"
        logger.warning("Не удалось отправить ЛС owner_id=%s kind=%s: %s", owner.id, kind, exc)
    except Exception as exc:  # noqa: BLE001
        log.error = f"Непредвиденная ошибка отправки: {exc}"
        logger.exception("Ошибка отправки ЛС owner_id=%s", owner.id)
    else:
        log.status = "sent"
        log.max_message_id = _extract_message_id(response)
        owner.dm_unavailable = False
        owner.dm_error = ""
    db.add(log)
    db.flush()
    return log


def last_sent_debt_at(db: Session, owner_id: int):
    return db.scalar(
        select(NotificationLog.created_at)
        .where(
            NotificationLog.owner_id == owner_id,
            NotificationLog.kind == "debt",
            NotificationLog.status == "sent",
        )
        .order_by(NotificationLog.created_at.desc())
        .limit(1)
    )


def latest_notification(db: Session, owner_id: int, kind: str) -> NotificationLog | None:
    return db.scalar(
        select(NotificationLog)
        .where(NotificationLog.owner_id == owner_id, NotificationLog.kind == kind)
        .order_by(NotificationLog.created_at.desc())
        .limit(1)
    )


def dedup_exists(db: Session, dedup_key: str) -> bool:
    return db.scalar(select(NotificationLog.id).where(NotificationLog.dedup_key == dedup_key)) is not None
