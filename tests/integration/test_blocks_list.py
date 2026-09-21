import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block

AUTH_HEADER = {"Authorization": "Bearer test"}


def authenticated_as(user_id: uuid.UUID):
    def override():
        return AuthenticatedContext(sub=str(user_id), role="USER", sid=str(uuid.uuid4()))

    return override


def _profile(user_id):
    return {
        "id": str(user_id),
        "username": f"@u{str(user_id)[:8]}",
        "displayName": "Nombre",
        "avatarUrl": None,
        "isPrivate": False,
    }


def _profiles_for(*omit):
    omitted = {str(user_id) for user_id in omit}

    async def fake(ids):
        return {i: _profile(i) for i in ids if i not in omitted}

    return patch("app.routers.blocks.get_profiles_batch", new=AsyncMock(side_effect=fake))


def _blocks(db_session, viewer, count):
    base = datetime(2026, 9, 1, tzinfo=UTC)
    rows = [
        Block(blocker_id=viewer, blocked_id=uuid.uuid4(), created_at=base + timedelta(minutes=i))
        for i in range(count)
    ]
    db_session.add_all(rows)
    db_session.commit()
    return rows


def test_lista_vacia(client):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4())

    with _profiles_for():
        response = client.get("/blocks", headers=AUTH_HEADER)

    assert response.status_code == 200
    assert response.json() == {"items": [], "nextCursor": None}


def test_lista_hidrata_y_ordena_del_mas_reciente_al_mas_viejo(client, db_session):
    viewer = uuid.uuid4()
    rows = _blocks(db_session, viewer, 3)
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    with _profiles_for():
        body = client.get("/blocks", headers=AUTH_HEADER).json()

    assert [item["id"] for item in body["items"]] == [str(r.blocked_id) for r in reversed(rows)]
    assert body["items"][0]["username"].startswith("@")
    assert body["nextCursor"] is None


def test_lista_pagina_de_a_20_con_cursor_estable(client, db_session):
    viewer = uuid.uuid4()
    _blocks(db_session, viewer, 25)
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    with _profiles_for():
        first = client.get("/blocks", headers=AUTH_HEADER).json()
        assert len(first["items"]) == 20
        assert first["nextCursor"] is not None

        second = client.get(
            "/blocks", params={"cursor": first["nextCursor"]}, headers=AUTH_HEADER
        ).json()

    assert len(second["items"]) == 5
    first_ids = {item["id"] for item in first["items"]}
    assert first_ids.isdisjoint({item["id"] for item in second["items"]})


def test_pagina_se_completa_cuando_identity_omite_perfiles(client, db_session):
    # Regresion del hallazgo P2 del review de PR #14: filtrar despues del limite
    # devolvia 19 items aunque quedaran 20 visibles.
    viewer = uuid.uuid4()
    rows = _blocks(db_session, viewer, 25)
    newest_first = list(reversed(rows))
    omitted = [newest_first[0].blocked_id, newest_first[5].blocked_id]
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    with _profiles_for(*omitted):
        body = client.get("/blocks", headers=AUTH_HEADER).json()

    assert len(body["items"]) == 20
    returned = {item["id"] for item in body["items"]}
    assert returned.isdisjoint({str(user_id) for user_id in omitted})


def test_pagina_exactamente_llena_no_deja_cursor_muerto(client, db_session):
    # Con 20 bloqueos justos no queda nada detras: un nextCursor no nulo le
    # pinta a mobile un boton "ver mas" que solo trae una pagina vacia.
    viewer = uuid.uuid4()
    _blocks(db_session, viewer, 20)
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    with _profiles_for():
        body = client.get("/blocks", headers=AUTH_HEADER).json()

    assert len(body["items"]) == 20
    assert body["nextCursor"] is None


def test_paginas_consecutivas_cubren_todas_las_filas_visibles(client, db_session):
    # El relleno de pagina avanza el cursor fila por fila: si el corte de las 20
    # cae en medio de un batch, la pagina siguiente tiene que arrancar justo ahi.
    # Sin duplicados (fila servida dos veces) ni huecos (fila que nadie devuelve).
    viewer = uuid.uuid4()
    rows = _blocks(db_session, viewer, 25)
    newest_first = list(reversed(rows))
    omitted = [newest_first[0].blocked_id, newest_first[5].blocked_id]
    visible = [str(row.blocked_id) for row in newest_first if row.blocked_id not in omitted]
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    with _profiles_for(*omitted):
        first = client.get("/blocks", headers=AUTH_HEADER).json()
        assert len(first["items"]) == 20
        assert first["nextCursor"] is not None

        second = client.get(
            "/blocks", params={"cursor": first["nextCursor"]}, headers=AUTH_HEADER
        ).json()

    returned = [item["id"] for item in first["items"]] + [item["id"] for item in second["items"]]
    assert len(returned) == len(set(returned))
    assert returned == visible
    assert len(visible) == 23
    assert second["nextCursor"] is None


def test_cursor_invalido_devuelve_400(client):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4())

    response = client.get("/blocks", params={"cursor": "abc"}, headers=AUTH_HEADER)

    assert response.status_code == 400


def test_lista_requiere_bearer(client):
    assert client.get("/blocks").status_code == 401
