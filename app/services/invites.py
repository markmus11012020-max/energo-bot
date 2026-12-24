from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Owner
from .settings_service import get_setting


def new_invite_token() -> str:
    # URL-safe без символов, которые могут мешать в deep-link payload.
    return secrets.token_urlsafe(18).replace("-", "x").replace("_", "y")


def invite_url(db: Session, owner: Owner) -> str | None:
    username = get_setting(db, "bot_username", "").strip().lstrip("@")
    if not username:
        return None
    return f"https://max.ru/{username}?start={owner.invite_token}"


def find_owner_by_invite_token(db: Session, token: str) -> Owner | None:
    token = (token or "").strip()
    if not token:
        return None
    return db.scalar(select(Owner).where(Owner.invite_token == token))


def find_owner_by_max_user_id(db: Session, user_id: int | None) -> Owner | None:
    if not user_id:
        return None
    return db.scalar(select(Owner).where(Owner.max_user_id == int(user_id)))


def reset_invite(db: Session, owner: Owner) -> None:
    owner.invite_token = new_invite_token()
    owner.max_user_id = None
    owner.linked_at = None
    owner.dm_unavailable = False
    owner.dm_error = ""
