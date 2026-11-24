"""Reglas compartidas de listas personalizadas (#42)."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import UserList

MAX_LISTS = 20
MAX_MEMBERS = 100
NAME_MAX = 25


def normalize_list_name(raw: str) -> str:
    name = raw.strip()
    if not name:
        raise HTTPException(status_code=422, detail="List name cannot be empty")
    if len(name) > NAME_MAX:
        raise HTTPException(status_code=422, detail=f"List name exceeds {NAME_MAX} characters")
    return name


def lock_owner(db: Session, owner_id: UUID) -> None:
    """Serializa las escrituras de listas de un dueño hasta el fin de la transacción."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('lists:' || :owner, 0))"),
        {"owner": str(owner_id)},
    )


def get_owned_list(db: Session, list_id: UUID, owner_id: UUID) -> UserList:
    row = db.query(UserList).filter(UserList.id == list_id, UserList.owner_id == owner_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="List not found")
    return row
