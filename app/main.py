from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .constants import utcnow
from .db import dispose_db, init_db, new_session
from .services.backups import ensure_storage_dirs
from .services.bootstrap import seed_initial_data
from .services.max_bootstrap import bootstrap_max
from .services.max_client import build_max_client
from .services.reminders import run_scheduler_tick
from .services.settings_service import now_local, set_setting
from .services.worker import process_pending_updates
from .web.routes import NotAuthenticated, STATIC_DIR, router

logger = logging.getLogger(__name__)


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _bot_worker_loop(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    while True:
        try:
            processed = await asyncio.to_thread(process_pending_updates, settings, app.state.max_client)
            await asyncio.sleep(0.2 if processed else 1.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка фонового обработчика событий MAX")
            await asyncio.sleep(5)


def _scheduler_once(app: FastAPI) -> dict:
    settings: Settings = app.state.settings
    db = new_session()
    try:
        local_now = now_local(db)
        result = run_scheduler_tick(db, local_now, app.state.max_client, settings, send_delay=0.6, run_backups=True)
        set_setting(db, "last_scheduler_tick", utcnow().isoformat(timespec="seconds"))
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _scheduler_loop(app: FastAPI) -> None:
    await asyncio.sleep(1.5)
    while True:
        try:
            result = await asyncio.to_thread(_scheduler_once, app)
            if result.get("general") or result.get("debt"):
                logger.info("Планировщик: отправлено общих=%s, долгов=%s", result.get("general"), result.get("debt"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка планировщика")
        await asyncio.sleep(20)


def _bootstrap_once(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    db = new_session()
    try:
        result = bootstrap_max(db, settings, app.state.max_client)
        if result.ok:
            logger.info("MAX bootstrap: %s", "; ".join(result.steps))
        else:
            logger.warning("MAX bootstrap не завершён: %s; шаги: %s", result.error, "; ".join(result.steps))
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Ошибка начальной настройки MAX")
    finally:
        db.close()


async def _bootstrap_task(app: FastAPI) -> None:
    try:
        await asyncio.to_thread(_bootstrap_once, app)
    except asyncio.CancelledError:
        raise


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings: Settings = app.state.settings
        init_db(settings.database_url)
        ensure_storage_dirs(settings)
        with new_session() as db:
            seed_initial_data(db, settings)
        app.state.max_client = build_max_client(settings)

        tasks: list[asyncio.Task] = []
        if settings.background_tasks_enabled:
            tasks.append(asyncio.create_task(_bot_worker_loop(app), name="bot-worker"))
        if settings.scheduler_enabled:
            tasks.append(asyncio.create_task(_scheduler_loop(app), name="scheduler"))
        if (
            settings.background_tasks_enabled
            and settings.max_bootstrap_enabled
            and app.state.max_client is not None
            and settings.normalized_base_url.startswith("https://")
        ):
            tasks.append(asyncio.create_task(_bootstrap_task(app), name="max-bootstrap"))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            if app.state.max_client is not None:
                app.state.max_client.close()
            dispose_db()

    app = FastAPI(title=settings.app_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.max_client = None

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/admin/static", StaticFiles(directory=str(STATIC_DIR)), name="admin-static")

    @app.exception_handler(NotAuthenticated)
    async def not_authenticated_handler(request: Request, exc: NotAuthenticated):
        return RedirectResponse("/admin/login", status_code=303)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    app.include_router(router)

    # Прогрев ссылок на БД для healthcheck в тестах/при старте не требуется.
    return app


app = create_app()
