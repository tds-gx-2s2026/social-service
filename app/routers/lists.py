"""CRUD de listas personalizadas del usuario autenticado."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import and_, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor
from app.database import get_db
from app.hydrated_pages import fill_hydrated_page
from app.identity_profiles import get_profiles_batch
from app.lists_policy import (
    MAX_LISTS,
    MAX_MEMBERS,
    get_owned_list,
    lock_owner,
    normalize_list_name,
)
from app.models import Follow, FollowStatus, ListMember, UserList
from app.pair_locks import lock_user_pair
from app.schemas import (
    ListCollectionResponse,
    ListCreateRequest,
    ListItem,
    ListMemberItem,
    ListMemberListResponse,
    ListMemberResponse,
    ListUpdateRequest,
)

router = APIRouter(prefix="/lists", tags=["lists"])


def _item(row: UserList, member_count: int, contains_member: bool | None = None) -> ListItem:
    return ListItem(
        id=row.id,
        name=row.name,
        memberCount=member_count,
        createdAt=row.created_at,
        containsMember=contains_member,
    )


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
    member: UUID | None = None,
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
    if member is None:
        return ListCollectionResponse(items=[_item(row, count) for row, count in rows])
    containing = {
        list_id
        for (list_id,) in db.query(ListMember.list_id).filter(
            ListMember.member_id == member,
            ListMember.list_id.in_([row.id for row, _ in rows]),
        )
    }
    return ListCollectionResponse(
        items=[_item(row, count, row.id in containing) for row, count in rows]
    )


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
    owner = UUID(current_user.sub)
    # Mismo lock que POST/PATCH/PUT: un PUT de miembro concurrente no inserta en una lista borrada.
    lock_owner(db, owner)
    row = get_owned_list(db, list_id, owner)
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.get("/{list_id}/members", response_model=ListMemberListResponse)
async def list_members(
    list_id: UUID,
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_owned_list(db, list_id, UUID(current_user.sub))

    def rows(after, limit):
        q = db.query(ListMember).filter(ListMember.list_id == list_id)
        if after:
            at, id_ = after
            q = q.filter(
                or_(
                    ListMember.added_at < at,
                    and_(ListMember.added_at == at, ListMember.member_id < id_),
                )
            )
        return (
            q.order_by(ListMember.added_at.desc(), ListMember.member_id.desc()).limit(limit).all()
        )

    entries, next_cursor = await fill_hydrated_page(
        fetch_rows=rows,
        profile_id=lambda x: x.member_id,
        keyset=lambda x: (x.added_at, x.member_id),
        fetch_profiles=get_profiles_batch,
        after=decode_cursor(cursor),
        max_passes=5,
    )
    return ListMemberListResponse(
        items=[
            ListMemberItem(
                id=row.member_id,
                username=p["username"],
                displayName=p["displayName"],
                avatarUrl=p.get("avatarUrl"),
                addedAt=row.added_at,
            )
            for row, p in entries
        ],
        nextCursor=next_cursor,
    )


@router.put("/{list_id}/members/{user_id}", response_model=ListMemberResponse)
def add_member(
    list_id: UUID,
    user_id: UUID,
    response: Response,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    owner = UUID(current_user.sub)
    if user_id == owner:
        raise HTTPException(status_code=400, detail="Cannot add yourself to a list")
    # Orden fijo: dueño primero y par despues; unfollow toma solo el par.
    lock_owner(db, owner)
    get_owned_list(db, list_id, owner)
    lock_user_pair(db, owner, user_id)
    following = (
        db.query(Follow.id)
        .filter(
            Follow.follower_id == owner,
            Follow.followee_id == user_id,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .first()
    )
    if following is None:
        db.rollback()
        raise HTTPException(status_code=409, detail="NOT_FOLLOWING")
    if _member_count(db, list_id) >= MAX_MEMBERS:
        already = (
            db.query(ListMember.member_id)
            .filter(ListMember.list_id == list_id, ListMember.member_id == user_id)
            .first()
        )
        if already is None:
            db.rollback()
            raise HTTPException(status_code=409, detail="LIST_MEMBER_LIMIT_REACHED")
    inserted = db.execute(
        insert(ListMember)
        .values(list_id=list_id, member_id=user_id)
        .on_conflict_do_nothing()
        .returning(ListMember.member_id)
    ).first()
    db.commit()
    response.status_code = 201 if inserted is not None else 200
    return {"member": True}


@router.delete("/{list_id}/members/{user_id}", status_code=204)
def remove_member(
    list_id: UUID,
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_owned_list(db, list_id, UUID(current_user.sub))
    db.query(ListMember).filter(
        ListMember.list_id == list_id, ListMember.member_id == user_id
    ).delete(synchronize_session=False)
    db.commit()
    return Response(status_code=204)
