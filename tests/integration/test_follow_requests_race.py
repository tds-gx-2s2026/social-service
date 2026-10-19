"""Las decisiones del destinatario tienen que sobrevivir al interleaving.

Mismo esquema que test_blocks_follow_race.py: dos conexiones reales, un hilo
por request y un parche que fuerza el orden peligroso.
"""

import asyncio
import threading
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.auth import AuthenticatedContext
from app.models import Block, Follow, FollowStatus
from app.pair_locks import pair_is_blocked
from app.routers.blocks import create_block
from app.routers.follow_requests import approve_follow_request
from app.routers.follows import delete_follow

TURNO_DEL_OTRO = 1.0


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _pending(db, follower, followee):
    db.add(Follow(follower_id=follower, followee_id=followee, status=FollowStatus.PENDING))
    db.commit()


def _call(session_factory, handler, **kwargs):
    session = session_factory()
    try:
        return asyncio.run(handler(db=session, **kwargs))
    except HTTPException as error:
        return error
    finally:
        session.close()


def test_dos_aprobaciones_en_paralelo_dejan_una_fila(db_session, session_factory):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _pending(db_session, requester, owner)
    barrier = threading.Barrier(2)
    results = []

    def approve():
        barrier.wait()
        results.append(
            _call(
                session_factory,
                approve_follow_request,
                requester_id=requester,
                current_user=_context(owner),
            )
        )

    threads = [threading.Thread(target=approve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads), "un hilo quedo colgado"

    assert all(not isinstance(result, HTTPException) for result in results)
    assert [result.followersCount for result in results] == [1, 1]
    db_session.expire_all()
    assert db_session.query(Follow).count() == 1


def test_aprobar_contra_cancelar_nunca_deja_follow(db_session, session_factory):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _pending(db_session, requester, owner)
    barrier = threading.Barrier(2)

    def approve():
        barrier.wait()
        _call(
            session_factory,
            approve_follow_request,
            requester_id=requester,
            current_user=_context(owner),
        )

    def cancel():
        barrier.wait()
        _call(session_factory, delete_follow, user_id=owner, current_user=_context(requester))

    threads = [threading.Thread(target=approve), threading.Thread(target=cancel)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads), "un hilo quedo colgado"

    # Gane quien gane, cancelar borra la fila: si va despues, es un unfollow.
    db_session.expire_all()
    assert db_session.query(Follow).count() == 0


def test_bloqueo_concurrente_con_la_aprobacion_no_deja_follow(db_session, session_factory):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _pending(db_session, requester, owner)
    aprobacion_paso_el_chequeo = threading.Event()
    bloqueo_termino = threading.Event()

    def bloquear():
        aprobacion_paso_el_chequeo.wait(timeout=10)
        with patch("app.routers.blocks.assert_user_exists", new=AsyncMock(return_value=None)):
            _call(session_factory, create_block, user_id=owner, current_user=_context(requester))
        bloqueo_termino.set()

    def chequeo_que_cede_el_turno(db, first, second):
        resultado = pair_is_blocked(db, first, second)
        # El bloqueo arranca con la aprobacion ya dentro del lock del par: tiene
        # que esperar a que confirme y recien ahi borrar el follow aceptado.
        aprobacion_paso_el_chequeo.set()
        bloqueo_termino.wait(timeout=TURNO_DEL_OTRO)
        return resultado

    hilo = threading.Thread(target=bloquear, daemon=True)
    hilo.start()
    with patch("app.routers.follow_requests.pair_is_blocked", new=chequeo_que_cede_el_turno):
        aprobacion = _call(
            session_factory,
            approve_follow_request,
            requester_id=requester,
            current_user=_context(owner),
        )
    hilo.join(timeout=10)
    assert not hilo.is_alive(), "el bloqueo concurrente nunca termino"
    # Con el lock del par el bloqueo espera: la aprobacion siempre termina en 200.
    assert not isinstance(aprobacion, HTTPException), "la aprobacion perdio la fila"
    assert aprobacion.status == "ACCEPTED"

    db_session.expire_all()
    assert db_session.query(Block).count() == 1
    assert db_session.query(Follow).count() == 0, "quedaron bloqueo y follow vivos a la vez"
