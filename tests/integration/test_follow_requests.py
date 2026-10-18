"""Contrato de /follow-requests contra Postgres real.

Identity se parchea: la hidratacion y la privacidad no son lo que se prueba aca.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from app.auth import AuthenticatedContext, get_current_user
from app.follow_counts import follow_counts
from app.main import app
from app.models import Block, Follow, FollowStatus
from app.routers.internal import accept_all_pending, delete_user

AUTH = {"Authorization": "Bearer test"}
NOT_FOUND = {"detail": "Follow request not found"}


def _as(user_id: uuid.UUID):
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(user_id), role="USER", sid=str(uuid.uuid4())
    )


def _identity(*omit):
    omitted = {str(user_id) for user_id in omit}

    async def fake(ids):
        return {
            i: {"id": i, "username": f"@u{i[:8]}", "displayName": "Nombre", "avatarUrl": None}
            for i in ids
            if i not in omitted
        }

    return patch("app.routers.follow_requests.get_profiles_batch", new=AsyncMock(side_effect=fake))


def _private_profile():
    return patch("app.routers.profiles.get_user_privacy", new=AsyncMock(return_value=True))


def _follow(db, follower, followee, status=FollowStatus.PENDING, minutes=0):
    row = Follow(
        follower_id=follower,
        followee_id=followee,
        status=status,
        created_at=datetime(2026, 10, 1, tzinfo=UTC) + timedelta(minutes=minutes),
        accepted_at=datetime.now(UTC) if status == FollowStatus.ACCEPTED else None,
    )
    db.add(row)
    db.commit()
    return row


def _status(db, follower, followee):
    db.expire_all()
    row = db.query(Follow).filter_by(follower_id=follower, followee_id=followee).first()
    return None if row is None else row.status


def test_lista_solo_las_pendientes_recibidas(client, db_session):
    owner, requester, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _follow(db_session, other, owner, status=FollowStatus.ACCEPTED)
    _follow(db_session, owner, other)  # una que el owner envio, no recibio
    _as(owner)

    with _identity():
        body = client.get("/follow-requests", headers=AUTH).json()

    assert [item["id"] for item in body["items"]] == [str(requester)]
    assert body["nextCursor"] is None


def test_aprobar_habilita_al_solicitante_y_cuenta_el_seguidor(client, db_session):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(owner)

    response = client.post(f"/follow-requests/{requester}/approve", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"status": "ACCEPTED", "followersCount": 1}
    _as(requester)
    with _private_profile():
        social = client.get(f"/profiles/{owner}/social", headers=AUTH).json()
    assert social["viewerFollowStatus"] == "ACCEPTED"
    assert social["canViewPosts"] is True
    db_session.expire_all()
    assert follow_counts(db_session, requester).following == 1


def test_id_de_solicitante_no_uuid_devuelve_422(client):
    _as(uuid.uuid4())

    approve = client.post("/follow-requests/no-es-un-uuid/approve", headers=AUTH)
    reject = client.delete("/follow-requests/no-es-un-uuid", headers=AUTH)

    assert approve.status_code == 422
    assert reject.status_code == 422


def test_aprobar_dos_veces_devuelve_200_y_una_sola_fila(client, db_session):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(owner)

    first = client.post(f"/follow-requests/{requester}/approve", headers=AUTH)
    second = client.post(f"/follow-requests/{requester}/approve", headers=AUTH)

    assert first.status_code == second.status_code == 200
    assert second.json()["followersCount"] == 1
    assert db_session.query(Follow).count() == 1


def test_rechazar_vuelve_a_seguir(client, db_session):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(owner)

    response = client.delete(f"/follow-requests/{requester}", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"rejected": True}
    _as(requester)
    with _private_profile():
        social = client.get(f"/profiles/{owner}/social", headers=AUTH).json()
    assert social["viewerFollowStatus"] == "NONE"
    assert social["canViewPosts"] is False


def test_un_tercero_no_ve_ni_modifica_solicitudes_ajenas(client, db_session):
    owner, requester, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(third)

    with _identity():
        listed = client.get("/follow-requests", headers=AUTH).json()
    approve = client.post(f"/follow-requests/{requester}/approve", headers=AUTH)
    reject = client.delete(f"/follow-requests/{requester}", headers=AUTH)

    assert listed["items"] == []
    assert approve.status_code == reject.status_code == 404
    assert approve.json() == reject.json() == NOT_FOUND
    assert _status(db_session, requester, owner) == FollowStatus.PENDING


def test_aprobar_el_propio_id_devuelve_404(client):
    owner = uuid.uuid4()
    _as(owner)

    response = client.post(f"/follow-requests/{owner}/approve", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_uuid_en_mayusculas_se_normaliza(client, db_session):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(owner)

    response = client.post(f"/follow-requests/{str(requester).upper()}/approve", headers=AUTH)

    assert response.status_code == 200


def test_cuenta_que_paso_a_publica_con_la_lista_abierta(client, db_session):
    owner, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _follow(db_session, first, owner)
    _follow(db_session, second, owner)
    asyncio.run(accept_all_pending(str(owner), db_session))
    _as(owner)

    approve = client.post(f"/follow-requests/{first}/approve", headers=AUTH)
    reject = client.delete(f"/follow-requests/{second}", headers=AUTH)

    assert approve.status_code == 200
    assert reject.status_code == 404
    # Rechazar nunca saca a un seguidor ya aceptado.
    assert _status(db_session, second, owner) == FollowStatus.ACCEPTED


def test_aprobar_sin_solicitud_devuelve_404(client):
    _as(uuid.uuid4())

    response = client.post(f"/follow-requests/{uuid.uuid4()}/approve", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_aprobar_con_bloqueo_devuelve_404_y_no_acepta(client, db_session):
    # Fila PENDING que sobrevivio a un bloqueo (datos de antes de CA.3): el
    # re-chequeo bajo el lock la deja como esta.
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    db_session.add(Block(blocker_id=owner, blocked_id=requester))
    db_session.commit()
    _as(owner)

    response = client.post(f"/follow-requests/{requester}/approve", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert _status(db_session, requester, owner) == FollowStatus.PENDING


def test_decidir_entre_paginas_no_saltea_ni_repite(client, db_session):
    owner = uuid.uuid4()
    requesters = [uuid.uuid4() for _ in range(25)]
    for minutes, requester in enumerate(requesters):
        _follow(db_session, requester, owner, minutes=minutes)
    _as(owner)

    with _identity():
        page1 = client.get("/follow-requests", headers=AUTH).json()
        decided = [item["id"] for item in page1["items"][:3]]
        client.post(f"/follow-requests/{decided[0]}/approve", headers=AUTH)
        client.delete(f"/follow-requests/{decided[1]}", headers=AUTH)
        client.post(f"/follow-requests/{decided[2]}/approve", headers=AUTH)
        page2 = client.get(
            "/follow-requests", params={"cursor": page1["nextCursor"]}, headers=AUTH
        ).json()

    seen = [item["id"] for item in page1["items"]] + [item["id"] for item in page2["items"]]
    assert len(seen) == len(set(seen)) == 25
    assert page2["nextCursor"] is None


def test_lista_rellena_cuando_identity_omite_al_solicitante(client, db_session):
    owner = uuid.uuid4()
    requesters = [uuid.uuid4() for _ in range(22)]
    for minutes, requester in enumerate(requesters):
        _follow(db_session, requester, owner, minutes=minutes)
    _as(owner)

    with _identity(requesters[-1], requesters[-2]):
        body = client.get("/follow-requests", headers=AUTH).json()

    assert len(body["items"]) == 20
    assert body["nextCursor"] is None


def test_el_aviso_de_baja_borra_una_aprobacion_tardia(client, db_session):
    owner, requester = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, requester, owner)
    _as(owner)
    client.post(f"/follow-requests/{requester}/approve", headers=AUTH)

    asyncio.run(delete_user(requester, db_session))

    assert _status(db_session, requester, owner) is None
