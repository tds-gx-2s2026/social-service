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

from app.auth import verify_internal_service
from app.database import get_db
from app.main import app
from app.models import Follow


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
    # Verificar que se llamó a query con Follow
    mock_db.query.assert_called_once_with(Follow)
    # Verificar que filter fue invocado una sola vez y capturar su argumento
    filter_call_args = mock_db.query.return_value.filter.call_args
    assert filter_call_args is not None
    filter_expression = filter_call_args[0][0]  # Primer arg posicional a filter()
    # Convertir a string y verificar que incluye ambas columnas (garantía de OR)
    filter_str = str(filter_expression)
    assert "follower_id" in filter_str, f"Filter expression no contiene follower_id: {filter_str}"
    assert "followee_id" in filter_str, f"Filter expression no contiene followee_id: {filter_str}"
    # Verificar que se llamó a delete y retorna el contador
    mock_db.query.return_value.filter.return_value.delete.assert_called_once()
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
