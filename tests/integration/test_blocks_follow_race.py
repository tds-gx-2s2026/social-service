"""La exclusion entre follow y bloqueo tiene que sobrevivir al interleaving.

El re-chequeo de bloqueo dentro de POST /follows achica la ventana pero no la
cierra: bajo READ COMMITTED nada impide que el bloqueo confirme entre ese
SELECT y el INSERT del follow. Este test fuerza exactamente ese orden desde dos
conexiones y pide la invariante de CA.3: si hay bloqueo, no queda follow vivo.
"""

import asyncio
import threading
import uuid
from unittest.mock import AsyncMock, patch

from app.auth import AuthenticatedContext
from app.models import Block, Follow
from app.routers import follows as follows_module
from app.routers.blocks import create_block
from app.routers.follows import create_follow

# Cuanto espera el follow a que el bloqueo concurrente termine antes de seguir.
# Con el par serializado el bloqueo queda esperando el lock que tiene este mismo
# request, asi que agotar la espera es el camino sano y no una falla.
TURNO_DEL_BLOQUEO = 1.0


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def test_bloqueo_concurrente_no_deja_un_follow_vivo(db_session, session_factory):
    follower, target = uuid.uuid4(), uuid.uuid4()

    follow_paso_el_chequeo = threading.Event()
    bloqueo_termino = threading.Event()

    def bloquear():
        follow_paso_el_chequeo.wait()
        session = session_factory()
        try:
            with patch("app.routers.blocks.assert_user_exists", new=AsyncMock(return_value=None)):
                asyncio.run(
                    create_block(
                        user_id=follower,
                        current_user=_context(target),
                        db=session,
                    )
                )
        finally:
            session.close()
            bloqueo_termino.set()

    chequeo_original = follows_module._pair_is_blocked
    chequeos: list[bool] = []

    def chequeo_que_cede_el_turno(db, follower_id, user_id):
        resultado = chequeo_original(db, follower_id, user_id)
        chequeos.append(resultado)
        if len(chequeos) == 2:
            # Ventana que el re-chequeo deja abierta: el bloqueo confirma entre
            # este SELECT y el INSERT del follow.
            follow_paso_el_chequeo.set()
            bloqueo_termino.wait(timeout=TURNO_DEL_BLOQUEO)
        return resultado

    hilo = threading.Thread(target=bloquear)
    hilo.start()

    session = session_factory()
    try:
        with (
            patch("app.routers.follows._pair_is_blocked", new=chequeo_que_cede_el_turno),
            patch("app.routers.follows.get_user_privacy", new=AsyncMock(return_value=False)),
        ):
            asyncio.run(
                create_follow(
                    user_id=str(target),
                    current_user=_context(follower),
                    db=session,
                )
            )
    finally:
        session.close()

    hilo.join(timeout=10)
    assert not hilo.is_alive(), "el bloqueo concurrente nunca termino"

    db_session.expire_all()
    assert (
        db_session.query(Block)
        .filter(Block.blocker_id == target, Block.blocked_id == follower)
        .count()
        == 1
    )
    assert db_session.query(Follow).count() == 0, "quedaron bloqueo y follow vivos a la vez"
