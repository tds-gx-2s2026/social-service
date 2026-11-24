"""
Unit tests para POST /internal/users/{user_id}/deleted.

Aislamiento (estilo "London"): se reemplaza la sesión de base de datos
por un doble de prueba (MagicMock) para verificar únicamente la lógica
de decisión del endpoint sin Postgres real.
"""

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.auth import verify_internal_service
from app.database import get_db
from app.main import app
from app.models import Follow, FollowStatus, NotificationOutbox


@pytest.fixture
def mock_db():
    """Mock de sesión SQLAlchemy."""
    db = MagicMock()
    # Simular que delete() retorna un número (cantidad de filas eliminadas)
    db.query.return_value.filter.return_value.delete.return_value = 0
    return db


@pytest.fixture
def client(mock_db):
    """Cliente de prueba con db y guard mocked."""

    def override_get_db():
        yield mock_db

    def override_verify_internal_service():
        # Guard siempre pasa en los unit tests (se prueba en integración)
        return None

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[verify_internal_service] = override_verify_internal_service
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_delete_user_borra_follows_en_ambas_direcciones(client, mock_db):
    """Verifica bidireccionalidad: el filtro incluye tanto follower_id como followee_id."""
    user_id = str(uuid.uuid4())
    mock_db.query.return_value.filter.return_value.delete.return_value = 3

    response = client.post(f"/internal/users/{user_id}/deleted")

    assert response.status_code == 200
    # Verificar que se llamó a query con Follow (las listas se limpian aparte, tras el borrado)
    assert mock_db.query.call_args_list[0].args == (Follow,)
    # Verificar que filter fue invocado una sola vez y capturar su argumento
    filter_call_args = mock_db.query.return_value.filter.call_args_list[0]
    assert filter_call_args is not None
    filter_expression = filter_call_args[0][0]  # Primer arg posicional a filter()
    # Convertir a string y verificar que incluye ambas columnas (garantía de OR)
    filter_str = str(filter_expression)
    assert "follower_id" in filter_str, f"Filter expression no contiene follower_id: {filter_str}"
    assert "followee_id" in filter_str, f"Filter expression no contiene followee_id: {filter_str}"
    # Verificar que se llamó a delete y retorna el contador
    assert mock_db.query.return_value.filter.return_value.delete.call_count == 3
    # Verificar que se commitea
    mock_db.commit.assert_called_once()


def test_delete_user_devuelve_contador_correcto(client, mock_db):
    """Verifica que se retorna el contador exacto de filas borradas."""
    user_id = str(uuid.uuid4())
    mock_db.query.return_value.filter.return_value.delete.return_value = 5

    response = client.post(f"/internal/users/{user_id}/deleted")

    assert response.status_code == 200
    assert response.json() == {"deletedFollows": 5}


def test_delete_user_retorna_cero_cuando_no_hay_relaciones(client, mock_db):
    """Verifica que retorna 0 si el usuario no tiene relaciones (idempotencia)."""
    user_id = str(uuid.uuid4())
    mock_db.query.return_value.filter.return_value.delete.return_value = 0

    response = client.post(f"/internal/users/{user_id}/deleted")

    assert response.status_code == 200
    assert response.json() == {"deletedFollows": 0}


def test_delete_user_llama_commit_exactamente_una_vez(client, mock_db):
    """Verifica que db.commit() se llama una única vez."""
    user_id = str(uuid.uuid4())
    mock_db.query.return_value.filter.return_value.delete.return_value = 2

    client.post(f"/internal/users/{user_id}/deleted")

    mock_db.commit.assert_called_once()


def test_aceptar_pendientes_deja_un_evento_por_cada_fila_que_acepto(client, mock_db):
    # Una cuenta que pasa a pública acepta sus solicitudes: cada solicitante es
    # un seguidor nuevo para la notificación de H1 (udesa-x#45). El evento sale
    # sólo de las filas que este UPDATE pasó de PENDING a ACCEPTED (RETURNING).
    followee = uuid.uuid4()
    accepted = [uuid.uuid4(), uuid.uuid4()]
    mock_db.execute.return_value.scalars.return_value.all.return_value = accepted

    response = client.post(f"/internal/users/{followee}/accept-pending-follows")

    assert response.json() == {"accepted": 2}
    events = [
        call.args[0]
        for call in mock_db.add.call_args_list
        if isinstance(call.args[0], NotificationOutbox)
    ]
    assert sorted(event.actor_id for event in events) == sorted(accepted)
    assert all(event.recipient_id == followee for event in events)
    mock_db.commit.assert_called_once()


def test_aceptar_pendientes_filtra_por_pending_en_el_mismo_update(client, mock_db):
    # Si en paralelo aprueban una solicitud por /follow-requests/{id}/approve,
    # el WHERE status = PENDING del UPDATE evita aceptarla dos veces y que salgan
    # dos eventos (review de social-service#27).
    mock_db.execute.return_value.scalars.return_value.all.return_value = []

    client.post(f"/internal/users/{uuid.uuid4()}/accept-pending-follows")

    statement = mock_db.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(statement)
    assert sql.startswith("UPDATE follows SET status=")
    assert "follows.status = %(status_1)s" in sql
    assert statement.params["status_1"] == FollowStatus.PENDING
    assert sql.endswith("RETURNING follows.follower_id")
    assert not any(
        isinstance(call.args[0], NotificationOutbox) for call in mock_db.add.call_args_list
    )
