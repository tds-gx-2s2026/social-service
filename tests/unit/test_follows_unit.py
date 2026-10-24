"""
Unit tests para POST/DELETE /follows.

Aislamiento (estilo "London"): se reemplazan los colaboradores externos
(sesion de base de datos, llamada a Identity) por dobles de prueba, para
verificar unicamente la logica de decision del endpoint.

- DB session -> Stub/Mock (unittest.mock.MagicMock)
- get_user_privacy -> Stub (unittest.mock.patch, devuelve un valor fijo)
"""

import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.auth import AuthenticatedContext, get_current_user
from app.database import get_db
from app.main import app
from app.models import Block, Follow, FollowRequestLog, FollowStatus, NotificationOutbox


@pytest.fixture
def mock_db():
    db = MagicMock()
    db.query.return_value.filter.return_value.count.return_value = 0

    def _simulate_refresh(obj):
        # Simula lo que haria Postgres al hacer INSERT: completar los
        # defaults de columna (id, created_at) que en real no se resuelven
        # hasta el commit.
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)

    db.refresh.side_effect = _simulate_refresh
    return db


@pytest.fixture
def client(mock_db):
    def override_get_db():
        yield mock_db

    def override_get_current_user():
        return AuthenticatedContext(sub=str(uuid.uuid4()), role="USER", sid=str(uuid.uuid4()))

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_current_user
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_rechaza_seguirse_a_uno_mismo(client, mock_db):
    # Arrange: el usuario autenticado y el target son la misma persona
    same_id = "11111111-1111-1111-1111-111111111111"

    def override_same_user():
        return AuthenticatedContext(sub=same_id, role="USER", sid="sid-1")

    app.dependency_overrides[get_current_user] = override_same_user

    # Act
    response = client.post(f"/follows/{same_id}")

    # Assert
    assert response.status_code == 400
    assert response.json()["detail"] == "Cannot follow yourself"


def test_bloqueo_en_cualquier_direccion_devuelve_404(client, mock_db):
    # Arrange: el lookup de bloqueo (primera llamada a first) encuentra un Block
    existing_block = Block(id=uuid.uuid4(), blocker_id=uuid.uuid4(), blocked_id=uuid.uuid4())
    mock_db.query.return_value.filter.return_value.first.return_value = existing_block
    target_id = str(uuid.uuid4())

    # Act
    response = client.post(f"/follows/{target_id}")

    # Assert: 404 y no 403, para no delatar el bloqueo; no se crea nada
    assert response.status_code == 404
    assert response.json()["detail"] == "User not found"
    mock_db.add.assert_not_called()


def test_bloqueo_que_aparece_despues_del_await_devuelve_404(client, mock_db):
    # Arrange: el primer chequeo no ve bloqueo y tampoco hay follow previo, pero
    # el bloqueo se confirma mientras corre el await a Identity. side_effect:
    # bloqueo inicial (None), follow existente (None), re-chequeo (Block).
    aparecido = Block(id=uuid.uuid4(), blocker_id=uuid.uuid4(), blocked_id=uuid.uuid4())
    mock_db.query.return_value.filter.return_value.first.side_effect = [None, None, aparecido]
    target_id = str(uuid.uuid4())

    # Act
    with patch("app.routers.follows.get_user_privacy", return_value=False):
        response = client.post(f"/follows/{target_id}")

    # Assert: mismo 404 que el chequeo temprano y no se inserta la fila que
    # habria quedado viva junto al bloqueo.
    assert response.status_code == 404
    assert response.json()["detail"] == "User not found"
    mock_db.add.assert_not_called()


def test_crea_follow_accepted_para_cuenta_publica(client, mock_db):
    # Arrange: no existe follow previo; Identity dice que la cuenta es publica
    mock_db.query.return_value.filter.return_value.first.return_value = None
    target_id = str(uuid.uuid4())

    # Act
    with patch("app.routers.follows.get_user_privacy", return_value=False):
        response = client.post(f"/follows/{target_id}")

    # Assert: se crea inmediatamente en estado ACCEPTED
    assert response.status_code == 201
    assert response.json()["status"] == FollowStatus.ACCEPTED.value
    added = [call.args[0] for call in mock_db.add.call_args_list]
    assert sum(isinstance(item, Follow) for item in added) == 1
    assert sum(isinstance(item, FollowRequestLog) for item in added) == 1
    mock_db.commit.assert_called_once()


def test_un_follow_aceptado_deja_el_evento_de_nuevo_seguidor_en_el_outbox(client, mock_db):
    # H1 (udesa-x#45): el evento va en la misma transacción que el follow.
    mock_db.query.return_value.filter.return_value.first.return_value = None
    target_id = str(uuid.uuid4())

    with patch("app.routers.follows.get_user_privacy", return_value=False):
        client.post(f"/follows/{target_id}")

    events = [
        call.args[0]
        for call in mock_db.add.call_args_list
        if isinstance(call.args[0], NotificationOutbox)
    ]
    assert len(events) == 1
    assert events[0].event_type == "social.follow.accepted"
    assert str(events[0].recipient_id) == target_id
    assert events[0].sent_at is None


def test_crea_follow_pending_para_cuenta_privada(client, mock_db):
    # Arrange: no existe follow previo; Identity dice que la cuenta es privada
    mock_db.query.return_value.filter.return_value.first.return_value = None
    target_id = str(uuid.uuid4())

    # Act
    with patch("app.routers.follows.get_user_privacy", return_value=True):
        response = client.post(f"/follows/{target_id}")

    # Assert: queda pendiente de aprobacion
    assert response.status_code == 201
    assert response.json()["status"] == FollowStatus.PENDING.value
    # Una solicitud pendiente todavía no es un seguidor: no hay evento.
    added = [call.args[0] for call in mock_db.add.call_args_list]
    assert not any(isinstance(item, NotificationOutbox) for item in added)


def test_rechaza_la_solicitud_51_en_una_hora(client, mock_db):
    mock_db.query.return_value.filter.return_value.first.return_value = None
    mock_db.query.return_value.filter.return_value.count.return_value = 50

    response = client.post(f"/follows/{uuid.uuid4()}")

    assert response.status_code == 429
    assert response.json()["detail"] == "Too many follow requests, try again later"
    mock_db.add.assert_not_called()


def test_no_duplica_follow_existente(client, mock_db):
    # Arrange: ya existe una relacion entre estos dos usuarios
    existing_follow = Follow(
        id=uuid.uuid4(),
        follower_id=uuid.uuid4(),
        followee_id=uuid.uuid4(),
        status=FollowStatus.ACCEPTED,
        created_at=datetime.now(UTC),
    )
    # side_effect: primera llamada es el chequeo de bloqueo (None = no hay
    # bloqueo), la segunda es el lookup de follow existente.
    mock_db.query.return_value.filter.return_value.first.side_effect = [None, existing_follow]
    target_id = str(uuid.uuid4())

    # Act
    with patch("app.routers.follows.get_user_privacy", return_value=False):
        response = client.post(f"/follows/{target_id}")

    # Assert: se devuelve la relacion existente, sin crear una nueva
    assert response.status_code == 201
    mock_db.add.assert_not_called()


def test_follow_concurrente_devuelve_la_relacion_que_gano_la_unicidad(client, mock_db):
    target_id = str(uuid.uuid4())
    winner = Follow(
        id=uuid.uuid4(),
        follower_id=uuid.uuid4(),
        followee_id=uuid.UUID(target_id),
        status=FollowStatus.ACCEPTED,
        created_at=datetime.now(UTC),
    )
    # side_effect: chequeo de bloqueo (None), lookup de follow existente (None),
    # el re-chequeo de bloqueo posterior al await de privacidad (None), y el
    # lookup post-IntegrityError que revela al ganador de la carrera.
    mock_db.query.return_value.filter.return_value.first.side_effect = [None, None, None, winner]
    mock_db.commit.side_effect = IntegrityError("duplicate", {}, Exception("unique"))

    with patch("app.routers.follows.get_user_privacy", return_value=False):
        response = client.post(f"/follows/{target_id}")

    assert response.status_code == 201
    assert response.json()["id"] == str(winner.id)
    mock_db.rollback.assert_called_once()


def test_follow_no_oculta_un_error_de_integridad_ajeno_a_la_carrera(client, mock_db):
    target_id = str(uuid.uuid4())
    mock_db.query.return_value.filter.return_value.first.return_value = None
    failure = IntegrityError("foreign key", {}, Exception("unexpected"))
    mock_db.commit.side_effect = failure

    with (
        patch("app.routers.follows.get_user_privacy", return_value=False),
        pytest.raises(IntegrityError) as caught,
    ):
        client.post(f"/follows/{target_id}")

    assert caught.value is failure
    mock_db.rollback.assert_called_once()


def test_unfollow_devuelve_404_si_no_existe(client, mock_db):
    # Arrange: no hay ninguna relacion entre estos usuarios
    mock_db.query.return_value.filter.return_value.first.return_value = None
    target_id = str(uuid.uuid4())

    # Act
    response = client.delete(f"/follows/{target_id}")

    # Assert
    assert response.status_code == 404


def test_unfollow_elimina_relacion_existente(client, mock_db):
    # Arrange: existe una relacion ACCEPTED entre estos usuarios
    existing_follow = Follow(
        id=uuid.uuid4(),
        follower_id=uuid.uuid4(),
        followee_id=uuid.uuid4(),
        status=FollowStatus.ACCEPTED,
        created_at=datetime.now(UTC),
    )
    mock_db.query.return_value.filter.return_value.first.return_value = existing_follow
    mock_db.query.return_value.one.return_value = (3, 7)
    target_id = str(uuid.uuid4())

    # Act
    response = client.delete(f"/follows/{target_id}")

    # Assert: se elimina y confirma via commit
    assert response.status_code == 200
    assert response.json() == {
        "following": False,
        "viewerFollowingCount": 3,
        "targetFollowersCount": 7,
    }
    mock_db.delete.assert_called_once_with(existing_follow)
    mock_db.commit.assert_called_once()
