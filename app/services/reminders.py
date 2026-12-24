from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import (
    KIND_DEBT,
    KIND_GENERAL_5,
    KIND_GENERAL_10,
    PERIOD_STATUS_OPEN,
)
from ..models import NotificationLog, Owner, Payment
from . import payments as payments_service
from .backups import maybe_run_scheduled_backups
from .max_client import MaxClient, cb_button
from .notifications import dedup_exists, last_sent_debt_at, send_dm
from .periods import (
    current_due_period,
    ensure_periods,
    format_date_ru,
    period_label,
)
from .settings_service import (
    get_bool_setting,
    get_general_days,
    get_int_setting,
    get_setting,
    parse_reminder_time,
    to_local_naive,
)
from .templates import render_template

logger = logging.getLogger(__name__)


def _log_kind(day: int) -> str:
    if day == 5:
        return KIND_GENERAL_5
    if day == 10:
        return KIND_GENERAL_10
    return f"general_{day}"


def _general_template_key(day: int) -> str:
    return "tpl_general_10" if day == 10 else "tpl_general_5"


def _reminder_buttons(owner: Owner) -> list[list[dict[str, Any]]]:
    payments_payload = "menu:admin_payments" if owner.is_admin else "menu:my_payments"
    return [
        [cb_button("Сдать чек и показания", "menu:pay")],
        [cb_button("Данные о платежах", payments_payload), cb_button("В меню", "menu:main")],
    ]


def _progress_line(db: Session, period_id: int) -> str:
    if not get_bool_setting(db, "reminder_show_progress", True):
        return ""
    summary = payments_service.summary_for_period(db, period_id)
    if summary.total_due <= 0:
        return ""
    if summary.submitted <= 0:
        return f"По дому пока никто не сдал данные (0 из {summary.total_due})."
    return f"По дому уже сдали {summary.submitted} из {summary.total_due}."


def _now_utc_naive(now_local: datetime) -> datetime:
    return now_local.astimezone(timezone.utc).replace(tzinfo=None)


def _send_general_reminders(
    db: Session,
    now_local: datetime,
    max_client: MaxClient,
    send_delay: float,
) -> list[NotificationLog]:
    sent: list[NotificationLog] = []
    today = now_local.date()
    now_utc = _now_utc_naive(now_local)
    period = current_due_period(db, today)
    if period is None or period.status != PERIOD_STATUS_OPEN or period.opens_at > today:
        return sent
    include_all = get_bool_setting(db, "general_to_all", False)
    targets = payments_service.general_reminder_targets(db, period, include_all=include_all)
    if not targets:
        return sent
    template = get_setting(db, _general_template_key(today.day))
    progress = _progress_line(db, period.id)
    kind = _log_kind(today.day)

    for index, payment in enumerate(targets):
        owner = payment.owner
        dedup_key = f"general:{period.id}:{today.isoformat()}:{owner.id}"
        if dedup_exists(db, dedup_key):
            continue
        values = {
            "name": owner.full_name,
            "period_label": period_label(period),
            "title": period.title,
            "payment_for": period.payment_for,
            "due_date": format_date_ru(period.due_date),
        }
        text = render_template(template, values).strip()
        if payments_service.draft_partial_status(payment) == "receipt_only":
            text += "\n\nЧек уже получен — осталось прислать фото показаний счётчика."
        if progress:
            text += "\n\n" + progress
        log = send_dm(
            db,
            max_client,
            owner,
            text,
            kind,
            buttons=_reminder_buttons(owner),
            payment=payment,
            period=period,
            dedup_key=dedup_key,
            created_at=now_utc,
        )
        db.commit()
        sent.append(log)
        if send_delay and index < len(targets) - 1:
            time.sleep(send_delay)
    return sent


def _send_debt_reminders(
    db: Session,
    now_local: datetime,
    max_client: MaxClient,
    send_delay: float,
) -> list[NotificationLog]:
    sent: list[NotificationLog] = []
    today = now_local.date()
    now_utc = _now_utc_naive(now_local)
    interval_days = max(1, get_int_setting(db, "debt_interval_days", 3))
    overdue = payments_service.overdue_payments(db, today)
    if not overdue:
        return sent
    grouped: dict[int, list[Payment]] = defaultdict(list)
    owners: dict[int, Owner] = {}
    for payment in overdue:
        if payment.owner.dm_unavailable:
            continue
        grouped[payment.owner_id].append(payment)
        owners[payment.owner_id] = payment.owner

    template = get_setting(db, "tpl_debt")
    owner_items = sorted(grouped.items(), key=lambda item: item[0])
    for index, (owner_id, payments) in enumerate(owner_items):
        owner = owners[owner_id]
        last_at = last_sent_debt_at(db, owner_id)
        if last_at is not None:
            last_local = to_local_naive(db, last_at)
            if last_local is not None and (today - last_local.date()).days < interval_days:
                continue
        payments_sorted = sorted(payments, key=lambda p: p.period.due_date)
        lines = [payments_service.debt_period_line(p) for p in payments_sorted]
        first = payments_sorted[0]
        values = {
            "name": owner.full_name,
            "periods": "\n".join(lines),
            "period_label": period_label(first.period),
            "title": first.period.title,
            "payment_for": first.period.payment_for,
            "due_date": format_date_ru(first.period.due_date),
        }
        text = render_template(template, values).strip()
        log = send_dm(
            db,
            max_client,
            owner,
            text,
            KIND_DEBT,
            buttons=_reminder_buttons(owner),
            payment=first,
            period=first.period,
            dedup_key=None,
            created_at=now_utc,
        )
        db.commit()
        sent.append(log)
        if send_delay and index < len(owner_items) - 1:
            time.sleep(send_delay)
    return sent


def run_scheduler_tick(
    db: Session,
    now_local: datetime,
    max_client: MaxClient | None,
    settings: Settings,
    *,
    send_delay: float = 0.5,
    run_backups: bool = True,
) -> dict[str, Any]:
    """Один тик планировщика. Идемпотентность обеспечивается журналом и интервалами."""
    result: dict[str, Any] = {"periods_created": 0, "general": 0, "debt": 0}
    today = now_local.date()
    created = ensure_periods(db, today=today)
    result["periods_created"] = len(created)

    if run_backups:
        try:
            maybe_run_scheduled_backups(db, settings, now_local)
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка планировщика бэкапов")

    reminder_time = parse_reminder_time(db)
    if (now_local.hour, now_local.minute) < (reminder_time.hour, reminder_time.minute):
        return result
    if max_client is None:
        logger.info("Планировщик: токен MAX не настроен, рассылка пропущена")
        return result

    general_days = get_general_days(db)
    if today.day in general_days:
        try:
            logs = _send_general_reminders(db, now_local, max_client, send_delay)
            result["general"] = sum(1 for log in logs if log.status == "sent")
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("Ошибка общих напоминаний")
    try:
        debt_logs = _send_debt_reminders(db, now_local, max_client, send_delay)
        result["debt"] = sum(1 for log in debt_logs if log.status == "sent")
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Ошибка напоминаний о долгах")
    return result
