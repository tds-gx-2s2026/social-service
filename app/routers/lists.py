"""CRUD de listas personalizadas del usuario autenticado."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.database import get_db
from app.lists_policy import MAX_LISTS, get_owned_list, lock_owner, normalize_list_name
from app.models import ListMember, UserList
from app.schemas import ListCollectionResponse, ListCreateRequest, ListItem, ListUpdateRequest

router = APIRouter(prefix="/lists", tags=["lists"])


def _item(row: UserList, member_count: int) -> ListItem:
    return ListItem(id=row.id, name=row.name, memberCount=member_count, createdAt=row.created_at)


def _member_count(db: Session, list_id: UUID) -> int:
    return (
        db.query(func.count())
        .select_from(ListMember)
        .filter(ListMember.list_id == list_id)
        .scalar()
    )


def _name_taken(db: Session, owner_id: UUID, name: str, exclude: UUID | None = None) -> bool:
    q = db.query(UserList.id).filter(
        UserList.owner_id == owner_id, func.lower(UserList.name) == name.lower()
    )
    if exclude is not None:
        q = q.filter(UserList.id != exclude)
    return q.first() is not None


@router.get("", response_model=ListCollectionResponse)
def list_lists(
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(UserList, func.count(ListMember.member_id))
        .outerjoin(ListMember, ListMember.list_id == UserList.id)
        .filter(UserList.owner_id == UUID(current_user.sub))
        .group_by(UserList.id)
        .order_by(UserList.created_at.desc(), UserList.id.desc())
        .all()
    )
    return ListCollectionResponse(items=[_item(row, count) for row, count in rows])


@router.post("", status_code=201, response_model=ListItem)
def create_list(
    body: ListCreateRequest,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    owner = UUID(current_user.sub)
    name = normalize_list_name(body.name)
    lock_owner(db, owner)
    total = db.query(func.count()).select_from(UserList).filter(UserList.owner_id == owner).scalar()
    if total >= MAX_LISTS:
        db.rollback()
        raise HTTPException(status_code=409, detail="LIST_LIMIT_REACHED")
    if _name_taken(db, owner, name):
        db.rollback()
        raise HTTPException(status_code=409, detail="LIST_NAME_TAKEN")
    row = UserList(owner_id=owner, name=name)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="LIST_NAME_TAKEN") from None
    db.refresh(row)
    return _item(row, 0)


@router.patch("/{list_id}", response_model=ListItem)
def rename_list(
    list_id: UUID,
    body: ListUpdateRequest,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    owner = UUID(current_user.sub)
    name = normalize_list_name(body.name)
    lock_owner(db, owner)
    row = get_owned_list(db, list_id, owner)
    if _name_taken(db, owner, name, exclude=row.id):
        db.rollback()
        raise HTTPException(status_code=409, detail="LIST_NAME_TAKEN")
    row.name = name
    row.updated_at = datetime.now(UTC)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="LIST_NAME_TAKEN") from None
    db.refresh(row)
    return _item(row, _member_count(db, row.id))


@router.delete("/{list_id}", status_code=204)
def delete_list(
    list_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = get_owned_list(db, list_id, UUID(current_user.sub))
    db.delete(row)
    db.commit()
    return Response(status_code=204)
