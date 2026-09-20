import uuid

from app import auth
from app.models import Block
from app.routers import internal

KEY_HEADER = {"X-Internal-Api-Key": "test-key"}


def test_devuelve_bloqueos_en_ambas_direcciones(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    viewer, blocked_by_viewer, blocker_of_viewer = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    unrelated_a, unrelated_b = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Block(blocker_id=viewer, blocked_id=blocked_by_viewer),
            Block(blocker_id=blocker_of_viewer, blocked_id=viewer),
            Block(blocker_id=unrelated_a, blocked_id=unrelated_b),
        ]
    )
    db_session.commit()

    response = client.get(f"/internal/users/{viewer}/blocked-ids", headers=KEY_HEADER)

    assert response.status_code == 200
    body = response.json()
    assert set(body["blockedIds"]) == {str(blocked_by_viewer), str(blocker_of_viewer)}
    assert body["truncated"] is False


def test_sin_bloqueos_devuelve_lista_vacia(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(f"/internal/users/{uuid.uuid4()}/blocked-ids", headers=KEY_HEADER)

    assert response.json() == {"blockedIds": [], "truncated": False}


def test_pasado_el_tope_recorta_y_avisa(client, db_session, monkeypatch):
    # Se baja el tope en vez de insertar 1001 filas: lo que se verifica es el
    # recorte y el flag, no el numero exacto.
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    monkeypatch.setattr(internal, "MAX_BLOCKED_IDS", 2)
    viewer = uuid.uuid4()
    otros = [uuid.uuid4() for _ in range(3)]
    db_session.add_all([Block(blocker_id=viewer, blocked_id=otro) for otro in otros])
    db_session.commit()

    body = client.get(f"/internal/users/{viewer}/blocked-ids", headers=KEY_HEADER).json()

    assert len(body["blockedIds"]) == 2
    assert set(body["blockedIds"]) < {str(otro) for otro in otros}
    assert body["truncated"] is True


def test_requiere_api_key_interna(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(f"/internal/users/{uuid.uuid4()}/blocked-ids")

    assert response.status_code == 401


def test_rechaza_api_key_incorrecta(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(
        f"/internal/users/{uuid.uuid4()}/blocked-ids",
        headers={"X-Internal-Api-Key": "otra"},
    )

    assert response.status_code == 401
