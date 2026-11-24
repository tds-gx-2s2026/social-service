from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor
from app.database import get_db
from app.hydrated_pages import PAGE_SIZE as PAGE_SIZE
from app.hydrated_pages import fill_hydrated_page
from app.identity_profiles import assert_user_exists, get_profiles_batch
from app.lists_policy import remove_from_owner_lists
from app.models import Block, Follow
from app.pair_locks import lock_user_pair
from app.schemas import BlockListItem, BlockListResponse, BlockResponse, UnblockResponse

router = APIRouter(prefix="/blocks", tags=["blocks"])


# Tope de vueltas al rellenar la pagina: si Identity omite muchisimos perfiles
# preferimos una pagina corta antes que barrer la tabla entera en un request.
MAX_FILL_ROUNDS = 5


def _page_query(db: Session, blocker_id: UUID, cursor_value, limit: int):
    query = db.query(Block).filter(Block.blocker_id == blocker_id)
    if cursor_value is not None:
        cursor_time, cursor_id = cursor_value
        query = query.filter(
            or_(
                Block.created_at < cursor_time,
                and_(Block.created_at == cursor_time, Block.id < cursor_id),
            )
        )
    return query.order_by(Block.created_at.desc(), Block.id.desc()).limit(limit)


@router.post("/{user_id}", response_model=BlockResponse, status_code=201)
async def create_block(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Bloquea a user_id y rompe la relacion de seguimiento en ambos sentidos.

    Tambien saca a cada uno de las listas del otro (CA.3).

    Los contadores no se tocan: app/follow_counts.py los deriva de los follows
    ACCEPTED, asi que borrar las filas ya deja los numeros correctos.
    """
    blocker_id = UUID(current_user.sub)

    if blocker_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot block yourself")

    existing = (
        db.query(Block).filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id).first()
    )

    if existing is None:
        await assert_user_exists(str(user_id))

    # Desde aca el par queda serializado: un POST /follows en vuelo para estos
    # dos usuarios espera su turno en vez de confirmar contra un estado que este
    # request esta por cambiar.
    lock_user_pair(db, blocker_id, user_id)

    # CA.3: cae la relacion en cualquier direccion y en cualquier estado. Una
    # solicitud PENDING viva dejaria al bloqueado volver a entrar aceptandola.
    # Corre tambien cuando el bloqueo ya existia: el DELETE es idempotente y
    # sanea de paso cualquier follow que haya quedado de antes del lock.
    db.query(Follow).filter(
        or_(
            and_(Follow.follower_id == blocker_id, Follow.followee_id == user_id),
            and_(Follow.follower_id == user_id, Follow.followee_id == blocker_id),
        )
    ).delete(synchronize_session=False)
    remove_from_owner_lists(db, blocker_id, user_id)
    remove_from_owner_lists(db, user_id, blocker_id)

    if existing is not None:
        db.commit()
        return existing

    block = Block(blocker_id=blocker_id, blocked_id=user_id)
    db.add(block)

    try:
        db.commit()
    except IntegrityError:
        # Mismo criterio que POST /follows: la unicidad del par decide la
        # carrera entre dos dispositivos y el perdedor devuelve el bloqueo ya
        # creado, manteniendo el POST idempotente en vez de un 500.
        db.rollback()
        concurrent = (
            db.query(Block)
            .filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id)
            .first()
        )
        if concurrent is None:
            raise
        return concurrent

    db.refresh(block)
    return block


@router.delete("/{user_id}", response_model=UnblockResponse)
async def delete_block(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Levanta el bloqueo propio. No restaura los follows que CA.3 elimino."""
    blocker_id = UUID(current_user.sub)

    existing = (
        db.query(Block).filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id).first()
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Block not found")

    db.delete(existing)
    db.commit()
    return UnblockResponse()


@router.get("", response_model=BlockListResponse)
async def list_blocks(
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lista de bloqueados del usuario, hidratada contra Identity (CA.2).

    Social guarda solo UUIDs (spike #64), asi que el nombre y el avatar salen
    de Identity. Si Identity omite un id (cuenta eliminada o suspendida) la
    fila se descarta y la pagina se completa con la siguiente, para no devolver
    paginas cortas teniendo filas visibles de sobra.
    """
    blocker_id = UUID(current_user.sub)
    entries, next_cursor = await fill_hydrated_page(
        fetch_rows=lambda after, limit: _page_query(db, blocker_id, after, limit).all(),
        profile_id=lambda row: row.blocked_id,
        keyset=lambda row: (row.created_at, row.id),
        # Se resuelve en cada llamada: los tests parchean el nombre de este modulo.
        fetch_profiles=get_profiles_batch,
        after=decode_cursor(cursor),
        max_passes=MAX_FILL_ROUNDS,
    )
    return BlockListResponse(
        items=[
            BlockListItem(
                id=row.blocked_id,
                username=profile["username"],
                displayName=profile["displayName"],
                avatarUrl=profile.get("avatarUrl"),
                blockedAt=row.created_at,
            )
            for row, profile in entries
        ],
        nextCursor=next_cursor,
    )
