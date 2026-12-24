from __future__ import annotations

import csv
import hmac
import io
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import (
    KIND_LABELS,
    PERIOD_STATUS_LABELS,
    STATUS_BADGES,
    STATUS_LABELS,
    SUB_LABELS,
    utcnow,
)
from ..db import get_db, new_session
from ..models import (
    AdminUser,
    AuditLog,
    NotificationLog,
    Owner,
    Payment,
    Period,
    StoredFile,
)
from ..security import make_session_cookie, read_session_cookie, verify_password
from ..services import admin_actions
from ..services import payments as payments_service
from ..services.files import is_image_mime, is_pdf_mime, resolve_file_path
from ..services.invites import invite_url
from ..services.periods import (
    all_periods,
    format_date_ru,
    period_label,
    pick_display_period,
)
from ..services.settings_service import (
    DEFAULT_TEMPLATES,
    TEMPLATE_HINTS,
    TIMEZONES,
    get_all_settings,
    get_setting,
    now_local,
    to_local_naive,
)
from ..services.worker import enqueue_update

logger = logging.getLogger(__name__)

router = APIRouter()

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

SESSION_COOKIE = "energo_admin"
SESSION_MAX_AGE = 12 * 3600


class NotAuthenticated(Exception):
    pass


# ---------------------------------------------------------------------------
# Jinja helpers
# ---------------------------------------------------------------------------

def _localdt(value: datetime | None, tz_name: str = "Europe/Moscow") -> str:
    if value is None:
        return "—"
    try:
        tz = ZoneInfo(tz_name or "Europe/Moscow")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Europe/Moscow")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz).strftime("%d.%m.%Y %H:%M")


def _localdate(value: datetime | None, tz_name: str = "Europe/Moscow") -> str:
    if value is None:
        return "—"
    try:
        tz = ZoneInfo(tz_name or "Europe/Moscow")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Europe/Moscow")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz).strftime("%d.%m.%Y")


def _iso_to_local(value: str | None, tz_name: str = "Europe/Moscow") -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return _localdt(dt, tz_name)
    except ValueError:
        return value


def _money(value) -> str:
    return payments_service.format_money(value)


def _status_badge(status: str) -> str:
    return STATUS_BADGES.get(status, "muted")


templates.env.filters["localdt"] = _localdt
templates.env.filters["localdate"] = _localdate
templates.env.filters["iso_local"] = _iso_to_local
templates.env.filters["money"] = _money
templates.env.filters["date_ru"] = format_date_ru
templates.env.filters["initials"] = lambda s: "".join(part[:1].upper() for part in (s or "").split()[:2]) or "?"
templates.env.globals.update(
    status_label=lambda s: STATUS_LABELS.get(s, s),
    status_badge=_status_badge,
    period_status_label=lambda s: PERIOD_STATUS_LABELS.get(s, s),
    kind_label=lambda k: KIND_LABELS.get(k, k.replace("general_", "Напоминание ") if k.startswith("general_") else k),
    sub_label=lambda s: SUB_LABELS.get(s, s),
    sub_badge=lambda s: {"draft": "muted", "received": "info", "confirmed": "ok", "rejected": "bad", "cancelled": "muted"}.get(s, "muted"),
    is_image_mime=is_image_mime,
    is_pdf_mime=is_pdf_mime,
    period_label=period_label,
)


def _render(
    request: Request,
    db: Session,
    template: str,
    context: dict | None = None,
    *,
    session: dict | None = None,
    status_code: int = 200,
):
    settings: Settings = request.app.state.settings
    data = {
        "request": request,
        "app_name": settings.app_name,
        "admin_username": session.get("u") if session else None,
        "csrf": session.get("csrf") if session else "",
        "tz_name": get_setting(db, "timezone", "Europe/Moscow"),
        "base_url": settings.normalized_base_url,
    }
    if context:
        data.update(context)
    return templates.TemplateResponse(request=request, name=template, context=data, status_code=status_code)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _session_from_request(request: Request) -> dict | None:
    settings: Settings = request.app.state.settings
    return read_session_cookie(settings.secret_key, request.cookies.get(SESSION_COOKIE), SESSION_MAX_AGE)


def require_admin(request: Request) -> dict:
    session = _session_from_request(request)
    if session is None:
        raise NotAuthenticated()
    return session


def verify_csrf(session: dict = Depends(require_admin), csrf_token: str = Form("")) -> dict:
    if not hmac.compare_digest(session.get("csrf", ""), csrf_token or ""):
        raise HTTPException(status_code=400, detail="Неверный CSRF-токен. Обновите страницу и попробуйте снова.")
    return session


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _with_flash(path: str, ok: str | None = None, err: str | None = None, anchor: str = "") -> str:
    if ok:
        sep = "&" if "?" in path else "?"
        path = f"{path}{sep}ok={quote_plus(ok)}"
    if err:
        sep = "&" if "?" in path else "?"
        path = f"{path}{sep}err={quote_plus(err)}"
    if anchor:
        path += f"#{anchor}"
    return path


# ---------------------------------------------------------------------------
# Public routes
# ---------------------------------------------------------------------------

@router.get("/")
def root() -> RedirectResponse:
    return _redirect("/admin")


@router.get("/healthz")
def healthz(db: Session = Depends(get_db)) -> dict:
    db.execute(select(1))
    return {"status": "ok", "service": "energo-bot"}


@router.post("/webhook/max")
async def max_webhook(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    provided = request.headers.get("X-Max-Bot-Api-Secret", "")
    if not settings.max_webhook_secret or not hmac.compare_digest(provided, settings.max_webhook_secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    body = await request.body()
    if len(body) > 1_000_000:
        raise HTTPException(status_code=413, detail="Payload too large")
    try:
        update = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON") from exc
    if not isinstance(update, dict) or not update.get("update_type"):
        raise HTTPException(status_code=400, detail="Invalid update")
    db = new_session()
    try:
        enqueue_update(db, body, update)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Не удалось сохранить событие MAX")
        raise HTTPException(status_code=500, detail="Temporary error") from None
    finally:
        db.close()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------

@router.get("/admin/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    if _session_from_request(request) is not None:
        return _redirect("/admin")
    return _render(request, db, "login.html", {"error": None})


@router.post("/admin/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    username = username.strip()
    admin = db.scalar(select(AdminUser).where(AdminUser.username == username))
    if admin is None or not verify_password(password, admin.password_hash):
        return _render(request, db, "login.html", {"error": "Неверный логин или пароль.", "username": username}, status_code=400)
    token, _csrf = make_session_cookie(settings.secret_key, admin.username)
    admin.last_login_at = utcnow()
    db.commit()
    response = _redirect("/admin")
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=settings.normalized_base_url.startswith("https://"),
        path="/",
    )
    return response


@router.post("/admin/logout")
def logout(session: dict = Depends(verify_csrf)):
    response = _redirect("/admin/login")
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


# ---------------------------------------------------------------------------
# Dashboard & payments
# ---------------------------------------------------------------------------

@router.get("/admin")
def dashboard(
    request: Request,
    period_id: int | None = None,
    status: str | None = None,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    today = now_local(db).date()
    periods = all_periods(db)
    period = db.get(Period, period_id) if period_id else pick_display_period(db, today)
    if period_id and period is None:
        period = pick_display_period(db, today)

    payments: list[Payment] = []
    summary = None
    summary_text = ""
    filtered: list[Payment] = []
    if period is not None:
        payments = payments_service.get_payments_for_period(db, period.id)
        summary = payments_service.summary_for_period(db, period.id)
        summary_text = payments_service.summary_text_for_chat(period, summary, today)
        filtered = [p for p in payments if p.status == status] if status in STATUS_LABELS else payments

    owners = list(db.scalars(select(Owner).order_by(Owner.id)).all())
    unlinked = [o for o in owners if o.is_payer and o.max_user_id is None]
    admins = [o for o in owners if o.is_admin and o.max_user_id is None]

    owner_map = {o.id: o for o in owners}
    period_map = {p.id: p for p in periods}
    logs = list(db.scalars(select(NotificationLog).order_by(desc(NotificationLog.id)).limit(8)).all())
    recent_logs = [
        {
            "log": log,
            "owner": owner_map.get(log.owner_id),
            "period": period_map.get(log.period_id),
        }
        for log in logs
    ]
    settings_map = get_all_settings(db)
    bot_info = {
        "token_configured": bool(settings.max_bot_token),
        "username": settings_map.get("bot_username", ""),
        "webhook_registered_at": settings_map.get("webhook_registered_at", ""),
        "last_backup_at": settings_map.get("last_backup_at", ""),
        "last_scheduler_tick": settings_map.get("last_scheduler_tick", ""),
    }
    return _render(
        request,
        db,
        "dashboard.html",
        {
            "active_nav": "dashboard",
            "periods": periods,
            "period": period,
            "payments": filtered,
            "all_payments_count": len(payments),
            "summary": summary,
            "summary_text": summary_text,
            "status_filter": status or "",
            "unlinked": unlinked,
            "admins_unlinked": admins,
            "recent_logs": recent_logs,
            "bot_info": bot_info,
            "ok": ok,
            "err": err,
            "today": today,
        },
        session=session,
    )


@router.get("/admin/payments/{payment_id}")
def payment_detail(
    payment_id: int,
    request: Request,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    payment = payments_service.get_payment_full(db, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден")
    submissions = sorted(payment.submissions, key=lambda s: s.attempt_no, reverse=True)
    logs = list(
        db.scalars(
            select(NotificationLog)
            .where(NotificationLog.owner_id == payment.owner_id)
            .order_by(desc(NotificationLog.id))
            .limit(12)
        ).all()
    )
    summary = payments_service.summary_for_period(db, payment.period_id)
    return _render(
        request,
        db,
        "payment_detail.html",
        {
            "active_nav": "dashboard",
            "payment": payment,
            "owner": payment.owner,
            "period": payment.period,
            "submissions": submissions,
            "logs": logs,
            "summary": summary,
            "ok": ok,
            "err": err,
        },
        session=session,
    )


@router.post("/admin/payments/{payment_id}/action")
def payment_action(
    payment_id: int,
    request: Request,
    action: str = Form(""),
    amount: str = Form(""),
    comment: str = Form(""),
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    max_client = getattr(request.app.state, "max_client", None)
    ok, message = admin_actions.apply_payment_action(
        db, payment_id, action, amount, comment, settings, max_client, actor=session.get("u", "admin")
    )
    return _redirect(
        _with_flash(f"/admin/payments/{payment_id}", ok=message if ok else None, err=None if ok else message)
    )


# ---------------------------------------------------------------------------
# Owners
# ---------------------------------------------------------------------------

@router.get("/admin/owners")
def owners_page(
    request: Request,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    owners = list(db.scalars(select(Owner).order_by(Owner.is_payer.desc(), Owner.id)).all())
    rows = []
    for owner in owners:
        rows.append({"owner": owner, "invite_url": invite_url(db, owner)})
    settings_map = get_all_settings(db)
    return _render(
        request,
        db,
        "owners.html",
        {
            "active_nav": "owners",
            "rows": rows,
            "bot_username": settings_map.get("bot_username", ""),
            "token_configured": bool(request.app.state.settings.max_bot_token),
            "ok": ok,
            "err": err,
        },
        session=session,
    )


@router.post("/admin/owners")
def owner_create(
    request: Request,
    full_name: str = Form(""),
    unit: str = Form(""),
    share: str = Form(""),
    notes: str = Form(""),
    is_payer: str | None = Form(None),
    is_admin: str | None = Form(None),
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message, _owner = admin_actions.create_owner(
        db,
        full_name=full_name,
        unit=unit,
        share=share,
        is_payer=is_payer is not None,
        is_admin=is_admin is not None,
        notes=notes,
        actor=session.get("u", "admin"),
    )
    return _redirect(_with_flash("/admin/owners", ok=message if ok else None, err=None if ok else message))


@router.get("/admin/owners/{owner_id}")
def owner_edit_page(
    owner_id: int,
    request: Request,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    owner = db.get(Owner, owner_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Собственник не найден")
    payments_count = db.scalar(select(func.count(Payment.id)).where(Payment.owner_id == owner.id)) or 0
    return _render(
        request,
        db,
        "owner_edit.html",
        {
            "active_nav": "owners",
            "owner": owner,
            "invite_url": invite_url(db, owner),
            "bot_username": get_setting(db, "bot_username", ""),
            "token_configured": bool(request.app.state.settings.max_bot_token),
            "has_history": admin_actions.owner_has_history(db, owner.id),
            "payments_count": payments_count,
            "ok": ok,
            "err": err,
        },
        session=session,
    )


@router.post("/admin/owners/{owner_id}")
def owner_update(
    owner_id: int,
    request: Request,
    full_name: str = Form(""),
    unit: str = Form(""),
    share: str = Form(""),
    notes: str = Form(""),
    is_payer: str | None = Form(None),
    is_admin: str | None = Form(None),
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message = admin_actions.update_owner(
        db,
        owner_id,
        full_name=full_name,
        unit=unit,
        share=share,
        is_payer=is_payer is not None,
        is_admin=is_admin is not None,
        notes=notes,
        actor=session.get("u", "admin"),
    )
    return _redirect(
        _with_flash(f"/admin/owners/{owner_id}", ok=message if ok else None, err=None if ok else message)
    )


@router.post("/admin/owners/{owner_id}/invite")
def owner_reset_invite(
    owner_id: int,
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message = admin_actions.reset_owner_binding(db, owner_id, actor=session.get("u", "admin"))
    return _redirect(
        _with_flash(f"/admin/owners/{owner_id}", ok=message if ok else None, err=None if ok else message)
    )


@router.post("/admin/owners/{owner_id}/delete")
def owner_delete(
    owner_id: int,
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message = admin_actions.delete_owner(db, owner_id, actor=session.get("u", "admin"))
    if ok:
        return _redirect(_with_flash("/admin/owners", ok=message))
    return _redirect(_with_flash(f"/admin/owners/{owner_id}", err=message))


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

@router.get("/admin/periods")
def periods_page(
    request: Request,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    periods = all_periods(db)
    rows = []
    for period in periods:
        rows.append(
            {
                "period": period,
                "summary": payments_service.summary_for_period(db, period.id),
            }
        )
    return _render(
        request,
        db,
        "periods.html",
        {"active_nav": "periods", "rows": rows, "ok": ok, "err": err},
        session=session,
    )


@router.post("/admin/periods")
def period_create(
    code: str = Form(""),
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message, _period = admin_actions.create_period_by_code(db, code.strip(), actor=session.get("u", "admin"))
    return _redirect(_with_flash("/admin/periods", ok=message if ok else None, err=None if ok else message))


@router.post("/admin/periods/{period_id}/status")
def period_status(
    period_id: int,
    status: str = Form(""),
    session: dict = Depends(verify_csrf),
    db: Session = Depends(get_db),
):
    ok, message = admin_actions.set_period_status(db, period_id, status, actor=session.get("u", "admin"))
    return _redirect(_with_flash("/admin/periods", ok=message if ok else None, err=None if ok else message))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@router.get("/admin/settings")
def settings_page(
    request: Request,
    ok: str | None = None,
    err: str | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    settings_map = get_all_settings(db)
    return _render(
        request,
        db,
        "settings.html",
        {
            "active_nav": "settings",
            "settings_map": settings_map,
            "timezones": TIMEZONES,
            "template_hints": TEMPLATE_HINTS,
            "default_templates": DEFAULT_TEMPLATES,
            "bot_token_configured": bool(request.app.state.settings.max_bot_token),
            "ok": ok,
            "err": err,
        },
        session=session,
    )


@router.post("/admin/settings")
async def settings_save(
    request: Request,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    form = dict(await request.form())
    if not hmac.compare_digest(session.get("csrf", ""), str(form.get("csrf_token", ""))):
        raise HTTPException(status_code=400, detail="Неверный CSRF-токен. Обновите страницу.")
    ok, message = admin_actions.save_settings(db, {k: str(v) for k, v in form.items()}, actor=session.get("u", "admin"))
    return _redirect(_with_flash("/admin/settings", ok=message if ok else None, err=None if ok else message))


@router.post("/admin/change-password")
async def password_change(
    request: Request,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    form = dict(await request.form())
    if not hmac.compare_digest(session.get("csrf", ""), str(form.get("csrf_token", ""))):
        raise HTTPException(status_code=400, detail="Неверный CSRF-токен. Обновите страницу.")
    new_password = str(form.get("new_password", ""))
    confirm = str(form.get("confirm_password", ""))
    if new_password != confirm:
        return _redirect(_with_flash("/admin/settings", err="Пароли не совпадают."))
    ok, message = admin_actions.change_admin_password(
        db, session.get("u", ""), str(form.get("current_password", "")), new_password
    )
    return _redirect(_with_flash("/admin/settings", ok=message if ok else None, err=None if ok else message))


# ---------------------------------------------------------------------------
# Logs & export & files
# ---------------------------------------------------------------------------

@router.get("/admin/logs")
def logs_page(
    request: Request,
    page: int = 1,
    kind: str = "",
    status: str = "",
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    page = max(1, page)
    per_page = 50
    query = select(NotificationLog)
    count_query = select(func.count(NotificationLog.id))
    if kind:
        query = query.where(NotificationLog.kind == kind)
        count_query = count_query.where(NotificationLog.kind == kind)
    if status:
        query = query.where(NotificationLog.status == status)
        count_query = count_query.where(NotificationLog.status == status)
    total = db.scalar(count_query) or 0
    logs = list(
        db.scalars(query.order_by(desc(NotificationLog.id)).offset((page - 1) * per_page).limit(per_page)).all()
    )
    owners = {o.id: o for o in db.scalars(select(Owner)).all()}
    periods = {p.id: p for p in db.scalars(select(Period)).all()}
    log_rows = [{"log": log, "owner": owners.get(log.owner_id), "period": periods.get(log.period_id)} for log in logs]
    audit_rows = list(db.scalars(select(AuditLog).order_by(desc(AuditLog.id)).limit(40)).all())
    pages = max(1, (total + per_page - 1) // per_page)
    return _render(
        request,
        db,
        "logs.html",
        {
            "active_nav": "logs",
            "log_rows": log_rows,
            "audit_rows": audit_rows,
            "page": page,
            "pages": pages,
            "total": total,
            "kind": kind,
            "status": status,
            "kinds": list(KIND_LABELS.keys()),
        },
        session=session,
    )


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@"):
        text = "'" + text
    return text


@router.get("/admin/export.csv")
def export_csv(
    request: Request,
    period_id: int | None = None,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    period = db.get(Period, period_id) if period_id else pick_display_period(db, now_local(db).date())
    if period is None:
        raise HTTPException(status_code=404, detail="Период не найден")
    payments = payments_service.get_payments_for_period(db, period.id)
    owner_ids = [p.owner_id for p in payments]
    owner_map = {o.id: o for o in db.scalars(select(Owner).where(Owner.id.in_(owner_ids))).all()} if owner_ids else {}
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Период",
            "Оплата за",
            "Срок оплаты",
            "Собственник",
            "Объект",
            "Доля",
            "Статус",
            "Сумма, руб.",
            "Дата сдачи",
            "Дата подтверждения",
            "Комментарий администратора",
            "Последнее вложение (чек)",
            "Последнее вложение (показания)",
        ]
    )
    for payment in payments:
        owner = owner_map.get(payment.owner_id) or payment.owner
        submitted_local = to_local_naive(db, payment.last_submission_at)
        confirmed_local = to_local_naive(db, payment.confirmed_at)
        latest = payments_service.latest_submission(payment)
        receipt = latest.receipt if latest else None
        meter = latest.meter if latest else None
        writer.writerow(
            [
                _csv_safe(period.code),
                _csv_safe(period.payment_for),
                format_date_ru(period.due_date),
                _csv_safe(owner.full_name),
                _csv_safe(owner.unit),
                _csv_safe(owner.share),
                _csv_safe(STATUS_LABELS.get(payment.status, payment.status)),
                _csv_safe(f"{payment.amount:.2f}".replace(".", ",") if payment.amount is not None else ""),
                submitted_local.strftime("%d.%m.%Y %H:%M") if submitted_local else "",
                confirmed_local.strftime("%d.%m.%Y %H:%M") if confirmed_local else "",
                _csv_safe(payment.admin_comment),
                _csv_safe(receipt.original_name if receipt else ""),
                _csv_safe(meter.original_name if meter else ""),
            ]
        )
    content = "\ufeff" + output.getvalue()
    filename = f"oplata-{period.code}.csv"
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


@router.get("/admin/files/{file_id}")
def admin_file(
    file_id: int,
    request: Request,
    session: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stored = db.get(StoredFile, file_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Файл не найден")
    settings: Settings = request.app.state.settings
    try:
        path = resolve_file_path(settings, stored)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Файл отсутствует на диске") from None
    if not path.exists():
        raise HTTPException(status_code=404, detail="Файл отсутствует на диске")
    inline = is_image_mime(stored.mime) or is_pdf_mime(stored.mime)
    response = FileResponse(
        path,
        media_type=stored.mime,
        filename=stored.original_name or path.name,
        content_disposition_type="inline" if inline else "attachment",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
    return response
