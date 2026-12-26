"""Outils communs aux pages HTML et à leurs appels JavaScript."""

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.connection import Connection
from app.models.user import User

templates = Jinja2Templates(directory="app/templates")


def _session_user(request: Request, db: Session) -> User | None:
    token = request.cookies.get("access_token")
    email = decode_access_token(token) if token else None
    return db.query(User).filter(User.email == email).first() if email else None


def page_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Pour une page : renvoie vers la connexion si la session a expiré."""
    user = _session_user(request, db)
    if user is None:
        raise HTTPException(303, headers={"Location": "/dashboard/login"})
    return user


def action_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Pour un appel JavaScript : une erreur que la page peut afficher."""
    user = _session_user(request, db)
    if user is None:
        raise HTTPException(401, "Ta session a expiré. Reconnecte-toi.")
    return user


def iso(value: datetime | None) -> str | None:
    # Les dates sont stockées en UTC sans fuseau : on le précise pour le navigateur.
    return value.replace(tzinfo=UTC).isoformat() if value else None


def known_timezone(timezone: str) -> str:
    try:
        ZoneInfo(timezone)
    except (KeyError, ValueError, OSError):
        raise HTTPException(422, "Ce fuseau horaire n'est pas reconnu.") from None
    return timezone


def list_connections(db: Session, owner_id: uuid.UUID) -> list[Connection]:
    return (
        db.query(Connection)
        .filter(Connection.owner_id == owner_id)
        .order_by(Connection.is_demo.desc(), Connection.created_at)
        .all()
    )


def connection_names(db: Session, owner_id: uuid.UUID) -> dict[uuid.UUID, str]:
    return {connection.id: connection.name for connection in list_connections(db, owner_id)}
