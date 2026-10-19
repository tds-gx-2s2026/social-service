"""Serializacion de las operaciones que compiten sobre un mismo par de usuarios.

POST /follows y POST /blocks se pisan: el follow chequea que no haya bloqueo y
recien despues inserta, y bajo READ COMMITTED el bloqueo puede confirmar en el
medio, dejando bloqueo y follow vivos a la vez (CA.3). Repetir la lectura solo
achica la ventana. Un advisory lock transaccional sobre el par ordena las dos
operaciones de verdad: la que llega segunda espera y ve el estado confirmado
por la primera.
"""

from uuid import UUID

from sqlalchemy import and_, or_, text
from sqlalchemy.orm import Session

from app.models import Block

_LOCK_PAIR = text("SELECT pg_advisory_xact_lock(hashtextextended(:pair, 0))")


def lock_user_pair(db: Session, first: UUID | str, second: UUID | str) -> None:
    """Toma el lock del par hasta que termine la transaccion.

    La clave se arma con los dos ids ordenados, asi bloquear a->b y seguir
    b->a compiten por el mismo lock. Conviene tomarlo despues de las llamadas a
    Identity: sostenerlo sobre un round trip HTTP haria esperar al otro request
    todo ese tiempo.
    """
    low, high = sorted((str(first), str(second)))
    db.execute(_LOCK_PAIR, {"pair": f"{low}:{high}"})


def pair_is_blocked(db: Session, first: UUID | str, second: UUID | str) -> bool:
    """Hay bloqueo entre los dos, en cualquiera de las dos direcciones."""
    return (
        db.query(Block.id)
        .filter(
            or_(
                and_(Block.blocker_id == first, Block.blocked_id == second),
                and_(Block.blocker_id == second, Block.blocked_id == first),
            )
        )
        .first()
        is not None
    )
