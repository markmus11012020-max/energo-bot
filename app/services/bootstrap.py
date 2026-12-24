from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import AdminUser, Owner
from ..security import hash_password
from .invites import new_invite_token
from .periods import ensure_periods
from .settings_service import ensure_default_settings, get_setting, set_setting

logger = logging.getLogger(__name__)


def seed_admin(db: Session, settings: Settings) -> None:
    count = db.scalar(select(func.count(AdminUser.id))) or 0
    if count == 0:
        db.add(
            AdminUser(
                username=settings.admin_username,
                password_hash=hash_password(settings.admin_password),
            )
        )
        db.flush()
        logger.info("Создан администратор веб-панели: %s", settings.admin_username)


def seed_initial_data(db: Session, settings: Settings) -> None:
    ensure_default_settings(db)
    seed_admin(db, settings)

    # Отдельная карточка администратора для доступа к админ-просмотру в боте.
    admin_owner = db.scalar(select(Owner).where(Owner.is_admin.is_(True)).limit(1))
    if admin_owner is None:
        db.add(
            Owner(
                full_name="Администратор",
                unit="",
                is_payer=False,
                is_admin=True,
                invite_token=new_invite_token(),
                notes="Служебная карточка для доступа к данным о платежах в боте",
            )
        )
        db.flush()

    if get_setting(db, "initial_seed_done", "0") != "1":
        payers = db.scalar(select(func.count(Owner.id)).where(Owner.is_payer.is_(True))) or 0
        if payers == 0 and settings.seed_placeholder_owners > 0:
            for i in range(1, settings.seed_placeholder_owners + 1):
                db.add(
                    Owner(
                        full_name=f"Собственник {i}",
                        unit="",
                        is_payer=True,
                        is_admin=False,
                        invite_token=new_invite_token(),
                        notes="Заполните ФИО и объект",
                    )
                )
            db.flush()
        set_setting(db, "initial_seed_done", "1")

    ensure_periods(db)
    db.commit()


def seed_only(db: Session, settings: Settings) -> None:
    seed_initial_data(db, settings)
