"""Denuncias (#133) contra PostgreSQL real.

Identity se reemplaza con dobles como en test_blocks.py: aca se prueba la
persistencia, la ventana de 24 h, el conteo de denunciantes distintos y las
constraints. El contrato HTTP de /internal/users/{id}/under-review se prueba
del lado de identity-service.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Report, ReportReason, ReportStatus
from app.routers.reports import REVIEW_THRESHOLD

AUTH_HEADER = {"Authorization": "Bearer test"}


def authenticated_as(user_id: uuid.UUID, role: str = "USER"):
    def override():
        return AuthenticatedContext(sub=str(user_id), role=role, sid=str(uuid.uuid4()))

    return override


def _report(client, reporter, target, reason="SPAM", review=None):
    app.dependency_overrides[get_current_user] = authenticated_as(reporter)
    with (
        patch("app.routers.reports.assert_user_exists", new=AsyncMock()),
        patch("app.routers.reports.mark_under_review", new=review or AsyncMock()),
    ):
        return client.post(f"/reports/{target}", json={"reason": reason}, headers=AUTH_HEADER)


def test_denunciar_persiste_el_motivo(client, db_session):
    reporter, target = uuid.uuid4(), uuid.uuid4()

    response = _report(client, reporter, target, "IMPERSONATION")

    assert response.status_code == 201
    body = response.json()
    assert body["reportedId"] == str(target)
    assert body["reason"] == "IMPERSONATION"
    stored = db_session.query(Report).one()
    assert (stored.reporter_id, stored.reported_id, stored.reason) == (
        reporter,
        target,
        ReportReason.IMPERSONATION,
    )
    assert stored.resolved_at is None


def test_motivo_fuera_de_la_lista_devuelve_422(client, db_session):
    response = _report(client, uuid.uuid4(), uuid.uuid4(), "OTRO")

    assert response.status_code == 422
    assert db_session.query(Report).count() == 0


def test_segunda_denuncia_al_mismo_usuario_en_24_horas_devuelve_409(client, db_session):
    reporter, target = uuid.uuid4(), uuid.uuid4()
    assert _report(client, reporter, target).status_code == 201

    response = _report(client, reporter, target, "HARASSMENT")

    assert response.status_code == 409
    assert db_session.query(Report).count() == 1


def test_pasadas_24_horas_se_puede_volver_a_denunciar(client, db_session):
    reporter, target = uuid.uuid4(), uuid.uuid4()
    db_session.add(
        Report(
            reporter_id=reporter,
            reported_id=target,
            reason=ReportReason.SPAM,
            created_at=datetime.now(UTC) - timedelta(hours=24, minutes=1),
        )
    )
    db_session.commit()

    assert _report(client, reporter, target).status_code == 201
    assert db_session.query(Report).count() == 2


def test_la_quinta_cuenta_distinta_pone_la_cuenta_en_revision(client, db_session):
    target = uuid.uuid4()
    review = AsyncMock()

    for _ in range(REVIEW_THRESHOLD - 1):
        assert _report(client, uuid.uuid4(), target, review=review).status_code == 201
    review.assert_not_awaited()

    assert _report(client, uuid.uuid4(), target, review=review).status_code == 201
    review.assert_awaited_once_with(str(target))


def test_el_mismo_denunciante_repetido_cuenta_una_sola_vez(client, db_session):
    target, repeat = uuid.uuid4(), uuid.uuid4()
    old = datetime.now(UTC) - timedelta(days=3)
    db_session.add_all(
        [
            Report(
                reporter_id=repeat,
                reported_id=target,
                reason=ReportReason.SPAM,
                created_at=old - timedelta(days=n),
            )
            for n in range(REVIEW_THRESHOLD)
        ]
    )
    db_session.commit()
    review = AsyncMock()

    assert _report(client, uuid.uuid4(), target, review=review).status_code == 201

    review.assert_not_awaited()


def test_las_denuncias_resueltas_no_cuentan_para_el_umbral(client, db_session):
    target = uuid.uuid4()
    db_session.add_all(
        [
            Report(
                reporter_id=uuid.uuid4(),
                reported_id=target,
                reason=ReportReason.SPAM,
                status=ReportStatus.RESOLVED,
                resolved_at=datetime.now(UTC),
            )
            for _ in range(REVIEW_THRESHOLD)
        ]
    )
    db_session.commit()
    review = AsyncMock()

    assert _report(client, uuid.uuid4(), target, review=review).status_code == 201

    review.assert_not_awaited()


def test_si_identity_falla_al_poner_en_revision_no_queda_la_denuncia(client, db_session):
    from fastapi import HTTPException

    target = uuid.uuid4()
    for _ in range(REVIEW_THRESHOLD - 1):
        _report(client, uuid.uuid4(), target)
    failing = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    response = _report(client, uuid.uuid4(), target, review=failing)

    assert response.status_code == 503
    db_session.expire_all()
    assert db_session.query(Report).count() == REVIEW_THRESHOLD - 1


def test_dos_denunciantes_simultaneos_en_el_umbral_disparan_la_revision(session_factory):
    """La cuarta y la quinta llegan juntas: sin el lock cada una contaria cuatro."""
    import asyncio

    from app.routers.reports import create_report
    from app.schemas import ReportCreate

    target = uuid.uuid4()
    setup = session_factory()
    setup.add_all(
        [
            Report(reporter_id=uuid.uuid4(), reported_id=target, reason=ReportReason.SPAM)
            for _ in range(REVIEW_THRESHOLD - 2)
        ]
    )
    setup.commit()
    setup.close()

    review = AsyncMock()
    barrier = threading.Barrier(2)
    errors = []

    def worker():
        db = session_factory()
        try:
            barrier.wait()
            asyncio.run(
                create_report(
                    target,
                    ReportCreate(reason=ReportReason.SPAM),
                    AuthenticatedContext(sub=str(uuid.uuid4()), role="USER", sid="s"),
                    db,
                )
            )
        except Exception as error:  # pragma: no cover - solo para reportar
            errors.append(error)
        finally:
            db.close()

    with (
        patch("app.routers.reports.assert_user_exists", new=AsyncMock()),
        patch("app.routers.reports.mark_under_review", new=review),
    ):
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert errors == []
    assert review.await_count >= 1


def test_esperar_el_lock_no_frena_el_event_loop(session_factory):
    """Una denuncia espera el lock mientras la que lo tiene esta llamando a Identity.

    Las dos corren en el mismo event loop, como dos requests en un worker de
    uvicorn. Si la espera del lock bloqueara el loop, la que lo tiene nunca
    podria terminar su await y soltarlo. El lock_timeout hace que ese caso
    falle a los 3 s en vez de colgar el test.
    """
    import asyncio

    from sqlalchemy import text

    from app.routers.reports import create_report
    from app.schemas import ReportCreate

    target = uuid.uuid4()
    setup = session_factory()
    setup.add_all(
        [
            Report(reporter_id=uuid.uuid4(), reported_id=target, reason=ReportReason.SPAM)
            for _ in range(REVIEW_THRESHOLD - 1)
        ]
    )
    setup.commit()
    setup.close()

    def context():
        return AuthenticatedContext(sub=str(uuid.uuid4()), role="USER", sid="s")

    async def scenario():
        holder_db, waiter_db = session_factory(), session_factory()
        waiter_db.execute(text("SET lock_timeout = '3s'"))
        holding = asyncio.Event()

        async def slow_review(_user_id):
            holding.set()
            await asyncio.sleep(0.5)

        try:
            with (
                patch("app.routers.reports.assert_user_exists", new=AsyncMock()),
                patch("app.routers.reports.mark_under_review", new=slow_review),
            ):
                body = ReportCreate(reason=ReportReason.SPAM)
                holder = asyncio.create_task(create_report(target, body, context(), holder_db))
                await holding.wait()
                waiter = asyncio.create_task(create_report(target, body, context(), waiter_db))
                return await asyncio.gather(holder, waiter, return_exceptions=True)
        finally:
            holder_db.close()
            waiter_db.close()

    results = asyncio.run(scenario())

    assert [r for r in results if isinstance(r, BaseException)] == []
    check = session_factory()
    assert check.query(Report).filter(Report.reported_id == target).count() == REVIEW_THRESHOLD + 1
    check.close()


def test_la_base_rechaza_la_autodenuncia(db_session):
    user = uuid.uuid4()
    db_session.add(Report(reporter_id=user, reported_id=user, reason=ReportReason.SPAM))

    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_admin_lista_solo_pendientes_de_la_mas_nueva_a_la_mas_vieja(client, db_session):
    now = datetime.now(UTC)
    older, newer = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Report(
                id=older,
                reporter_id=uuid.uuid4(),
                reported_id=uuid.uuid4(),
                reason=ReportReason.SPAM,
                created_at=now - timedelta(hours=2),
            ),
            Report(
                id=newer,
                reporter_id=uuid.uuid4(),
                reported_id=uuid.uuid4(),
                reason=ReportReason.HARASSMENT,
                created_at=now - timedelta(hours=1),
            ),
            Report(
                reporter_id=uuid.uuid4(),
                reported_id=uuid.uuid4(),
                reason=ReportReason.SPAM,
                status=ReportStatus.RESOLVED,
                resolved_at=now,
            ),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4(), "MODERATOR")

    response = client.get("/admin/reports", headers=AUTH_HEADER)

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(newer), str(older)]
    assert response.json()["nextCursor"] is None


def test_usuario_comun_no_ve_las_denuncias(client):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4())

    assert client.get("/admin/reports", headers=AUTH_HEADER).status_code == 403


# --- GET /admin/reports/cases (#163) ---------------------------------------


def _seed_case(db_session, reported, reporters, *, reason=ReportReason.SPAM, last=None, **extra):
    """Siembra una denuncia pendiente de cada denunciante contra `reported`."""
    last = last or datetime.now(UTC)
    db_session.add_all(
        [
            Report(
                reporter_id=reporter,
                reported_id=reported,
                reason=reason,
                created_at=last - timedelta(minutes=index),
                **extra,
            )
            for index, reporter in enumerate(reporters)
        ]
    )
    db_session.commit()


def _get_cases(client, page=None):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4(), "MODERATOR")
    params = {} if page is None else {"page": page}
    return client.get("/admin/reports/cases", params=params, headers=AUTH_HEADER)


def test_casos_ordenados_por_denunciantes_distintos(client, db_session):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _seed_case(db_session, a, [uuid.uuid4() for _ in range(3)])
    _seed_case(db_session, b, [uuid.uuid4()])
    _seed_case(db_session, c, [uuid.uuid4() for _ in range(2)])

    response = _get_cases(client)

    assert response.status_code == 200
    assert [item["reportedId"] for item in response.json()["items"]] == [str(a), str(c), str(b)]


def test_casos_desempatan_por_denuncia_mas_reciente(client, db_session):
    now = datetime.now(UTC)
    a, b = uuid.uuid4(), uuid.uuid4()
    _seed_case(db_session, a, [uuid.uuid4() for _ in range(2)], last=now - timedelta(hours=3))
    _seed_case(db_session, b, [uuid.uuid4() for _ in range(2)], last=now - timedelta(hours=1))

    response = _get_cases(client)

    assert [item["reportedId"] for item in response.json()["items"]] == [str(b), str(a)]


def test_mismo_denunciante_repetido_no_suma_severidad(client, db_session):
    now = datetime.now(UTC)
    x, y = uuid.uuid4(), uuid.uuid4()
    repeated = uuid.uuid4()
    db_session.add_all(
        [
            Report(
                reporter_id=repeated,
                reported_id=x,
                reason=ReportReason.SPAM,
                created_at=now - timedelta(days=days),
            )
            for days in (1, 3, 5)
        ]
    )
    db_session.commit()
    _seed_case(db_session, y, [uuid.uuid4() for _ in range(2)], last=now - timedelta(days=10))

    items = _get_cases(client).json()["items"]

    assert [item["reportedId"] for item in items] == [str(y), str(x)]
    assert items[1]["reporterCount"] == 1
    assert items[1]["reportCount"] == 3


def test_caso_trae_desglose_de_motivos_y_denuncias_pendientes(client, db_session):
    now = datetime.now(UTC)
    target = uuid.uuid4()
    db_session.add_all(
        [
            Report(
                id=uuid.uuid4(),
                reporter_id=uuid.uuid4(),
                reported_id=target,
                reason=reason,
                created_at=now - timedelta(hours=hours),
            )
            for hours, reason in (
                (3, ReportReason.SPAM),
                (2, ReportReason.HARASSMENT),
                (1, ReportReason.SPAM),
            )
        ]
    )
    db_session.commit()
    newest_first = [
        str(row.id) for row in db_session.query(Report).order_by(Report.created_at.desc()).all()
    ]

    case = _get_cases(client).json()["items"][0]

    assert case["reasons"] == {"SPAM": 2, "HARASSMENT": 1}
    assert [report["id"] for report in case["reports"]] == newest_first
    assert case["reports"][0]["createdAt"] == case["lastReportedAt"]


def test_casos_excluyen_denuncias_cerradas(client, db_session):
    now = datetime.now(UTC)
    target, only_closed = uuid.uuid4(), uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4()])
    _seed_case(db_session, target, [uuid.uuid4()], status=ReportStatus.RESOLVED, resolved_at=now)
    _seed_case(db_session, target, [uuid.uuid4()], status=ReportStatus.DISMISSED, resolved_at=now)
    _seed_case(
        db_session, only_closed, [uuid.uuid4()], status=ReportStatus.RESOLVED, resolved_at=now
    )

    items = _get_cases(client).json()["items"]

    assert [item["reportedId"] for item in items] == [str(target)]
    assert items[0]["reporterCount"] == 1
    assert items[0]["reportCount"] == 1
    assert len(items[0]["reports"]) == 1


def test_denuncia_nueva_tras_resolver_abre_caso_desde_cero(client, db_session):
    now = datetime.now(UTC)
    target = uuid.uuid4()
    _seed_case(
        db_session,
        target,
        [uuid.uuid4() for _ in range(3)],
        status=ReportStatus.RESOLVED,
        resolved_at=now,
    )
    _seed_case(db_session, target, [uuid.uuid4()])

    case = _get_cases(client).json()["items"][0]

    assert case["reporterCount"] == 1
    assert case["reportCount"] == 1


def test_casos_paginan_de_a_20(client, db_session):
    for _ in range(21):
        _seed_case(db_session, uuid.uuid4(), [uuid.uuid4()])

    first = _get_cases(client).json()
    second = _get_cases(client, page=1).json()

    assert (len(first["items"]), first["page"], first["hasNext"]) == (20, 0, True)
    assert (len(second["items"]), second["page"], second["hasNext"]) == (1, 1, False)
    first_ids = {item["reportedId"] for item in first["items"]}
    assert second["items"][0]["reportedId"] not in first_ids


def test_pagina_fuera_de_rango_devuelve_vacia(client, db_session):
    _seed_case(db_session, uuid.uuid4(), [uuid.uuid4()])

    body = _get_cases(client, page=5).json()

    assert body == {"items": [], "page": 5, "hasNext": False}


def test_pagina_negativa_devuelve_422(client):
    assert _get_cases(client, page=-1).status_code == 422


def test_usuario_comun_no_ve_los_casos(client):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4())

    assert client.get("/admin/reports/cases", headers=AUTH_HEADER).status_code == 403


def test_constraint_estado_y_fecha_no_divergen(db_session):
    db_session.add(
        Report(
            reporter_id=uuid.uuid4(),
            reported_id=uuid.uuid4(),
            reason=ReportReason.SPAM,
            status=ReportStatus.RESOLVED,
            resolved_at=None,
        )
    )

    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# --- POST /admin/reports/{id}/dismiss y /cases/{id}/resolve (#163) ----------


def _dismiss(client, report_id, moderator=None, clear=None):
    app.dependency_overrides[get_current_user] = authenticated_as(
        moderator or uuid.uuid4(), "MODERATOR"
    )
    clear = clear or AsyncMock()
    with patch("app.routers.reports.clear_review", new=clear):
        response = client.post(f"/admin/reports/{report_id}/dismiss", headers=AUTH_HEADER)
    return response, clear


def _resolve(client, user_id, moderator=None, clear=None):
    app.dependency_overrides[get_current_user] = authenticated_as(
        moderator or uuid.uuid4(), "SUPERADMIN"
    )
    clear = clear or AsyncMock()
    with patch("app.routers.reports.clear_review", new=clear):
        response = client.post(f"/admin/reports/cases/{user_id}/resolve", headers=AUTH_HEADER)
    return response, clear


def _statuses(db_session, reported):
    db_session.expire_all()
    rows = db_session.query(Report).filter(Report.reported_id == reported).all()
    return sorted(row.status for row in rows)


def test_descartar_cierra_una_denuncia_y_baja_la_severidad(client, db_session):
    target, moderator = uuid.uuid4(), uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4(), uuid.uuid4()])
    report = db_session.query(Report).filter(Report.reported_id == target).first()

    response, clear = _dismiss(client, report.id, moderator)

    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["status"], body["resolvedBy"]) == (
        str(report.id),
        "DISMISSED",
        str(moderator),
    )
    assert body["resolvedAt"] is not None
    db_session.expire_all()
    stored = db_session.get(Report, report.id)
    assert stored.status == ReportStatus.DISMISSED
    assert stored.resolved_at is not None
    assert stored.resolved_by == moderator
    assert _get_cases(client).json()["items"][0]["reporterCount"] == 1
    clear.assert_not_awaited()


def test_descartar_denuncia_inexistente_devuelve_404(client):
    response, _ = _dismiss(client, uuid.uuid4())

    assert response.status_code == 404


def test_descartar_denuncia_ya_cerrada_devuelve_409(client, db_session):
    target = uuid.uuid4()
    _seed_case(
        db_session,
        target,
        [uuid.uuid4()],
        status=ReportStatus.RESOLVED,
        resolved_at=datetime.now(UTC),
    )
    report = db_session.query(Report).one()

    response, _ = _dismiss(client, report.id)

    assert response.status_code == 409
    assert _statuses(db_session, target) == [ReportStatus.RESOLVED]


def test_descartar_denuncia_contra_uno_mismo_devuelve_403(client, db_session):
    moderator = uuid.uuid4()
    _seed_case(db_session, moderator, [uuid.uuid4()])
    report = db_session.query(Report).one()

    response, _ = _dismiss(client, report.id, moderator)

    assert response.status_code == 403
    assert _statuses(db_session, moderator) == [ReportStatus.PENDING]


def test_descartar_la_ultima_pendiente_saca_la_revision(client, db_session):
    target = uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4()])
    # Las pendientes de otro usuario no cuentan.
    _seed_case(db_session, uuid.uuid4(), [uuid.uuid4()])
    report = db_session.query(Report).filter(Report.reported_id == target).one()

    response, clear = _dismiss(client, report.id)

    assert response.status_code == 200
    assert response.json()["status"] == "DISMISSED"
    clear.assert_awaited_once_with(str(target))
    assert _statuses(db_session, target) == [ReportStatus.DISMISSED]


def test_descartar_con_otras_pendientes_no_llama_a_identity(client, db_session):
    target = uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4(), uuid.uuid4()])
    _seed_case(
        db_session,
        target,
        [uuid.uuid4()],
        status=ReportStatus.DISMISSED,
        resolved_at=datetime.now(UTC),
    )
    report = (
        db_session.query(Report)
        .filter(Report.reported_id == target, Report.status == ReportStatus.PENDING)
        .first()
    )

    response, clear = _dismiss(client, report.id)

    assert response.status_code == 200
    clear.assert_not_awaited()
    assert _statuses(db_session, target) == [
        ReportStatus.DISMISSED,
        ReportStatus.DISMISSED,
        ReportStatus.PENDING,
    ]


def test_descartar_la_ultima_si_identity_falla_no_descarta(client, db_session):
    from fastapi import HTTPException

    target = uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4()])
    report = db_session.query(Report).one()
    failing = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    response, _ = _dismiss(client, report.id, clear=failing)

    assert response.status_code == 503
    assert _statuses(db_session, target) == [ReportStatus.PENDING]
    assert _get_cases(client).json()["items"][0]["reportedId"] == str(target)


def test_resolver_cierra_todas_las_pendientes_y_saca_la_revision(client, db_session):
    target, moderator = uuid.uuid4(), uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4() for _ in range(3)])

    response, clear = _resolve(client, target, moderator)

    assert response.status_code == 200
    assert response.json() == {"reportedId": str(target), "resolvedCount": 3}
    clear.assert_awaited_once_with(str(target))
    db_session.expire_all()
    rows = db_session.query(Report).filter(Report.reported_id == target).all()
    assert all(row.status == ReportStatus.RESOLVED for row in rows)
    assert all(row.resolved_at is not None and row.resolved_by == moderator for row in rows)
    assert _get_cases(client).json()["items"] == []


def test_resolver_no_toca_denuncias_ya_descartadas(client, db_session):
    target = uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4()])
    _seed_case(
        db_session,
        target,
        [uuid.uuid4()],
        status=ReportStatus.DISMISSED,
        resolved_at=datetime.now(UTC),
    )

    response, _ = _resolve(client, target)

    assert response.json()["resolvedCount"] == 1
    assert _statuses(db_session, target) == [ReportStatus.DISMISSED, ReportStatus.RESOLVED]


def test_resolver_sin_pendientes_devuelve_404(client, db_session):
    target = uuid.uuid4()
    _seed_case(
        db_session,
        target,
        [uuid.uuid4()],
        status=ReportStatus.DISMISSED,
        resolved_at=datetime.now(UTC),
    )

    response, clear = _resolve(client, target)

    assert response.status_code == 404
    clear.assert_not_awaited()


def test_resolver_si_identity_falla_no_cierra_nada(client, db_session):
    from fastapi import HTTPException

    target = uuid.uuid4()
    _seed_case(db_session, target, [uuid.uuid4() for _ in range(2)])
    failing = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    response, _ = _resolve(client, target, clear=failing)

    assert response.status_code == 503
    assert _statuses(db_session, target) == [ReportStatus.PENDING, ReportStatus.PENDING]


def test_resolver_caso_propio_devuelve_403(client, db_session):
    moderator = uuid.uuid4()
    _seed_case(db_session, moderator, [uuid.uuid4()])

    response, clear = _resolve(client, moderator, moderator)

    assert response.status_code == 403
    clear.assert_not_awaited()
    assert _statuses(db_session, moderator) == [ReportStatus.PENDING]


@pytest.mark.parametrize(
    "path", ["/admin/reports/{id}/dismiss", "/admin/reports/cases/{id}/resolve"]
)
def test_usuario_comun_no_puede_cerrar_denuncias(client, path):
    app.dependency_overrides[get_current_user] = authenticated_as(uuid.uuid4())

    response = client.post(path.format(id=uuid.uuid4()), headers=AUTH_HEADER)

    assert response.status_code == 403


def test_descartar_mientras_se_resuelve_no_frena_el_event_loop(session_factory):
    """Un descarte espera el lock del usuario mientras el resolve que lo tiene llama a Identity.

    Igual que test_esperar_el_lock_no_frena_el_event_loop: si la espera del
    descarte bloqueara el loop, el resolve nunca terminaria su await. Cuando el
    resolve confirma, la denuncia ya esta cerrada y el descarte responde 409.
    """
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy import text

    from app.routers.reports import dismiss_report, resolve_case

    target = uuid.uuid4()
    setup = session_factory()
    report = Report(reporter_id=uuid.uuid4(), reported_id=target, reason=ReportReason.SPAM)
    setup.add(report)
    setup.commit()
    report_id = report.id
    setup.close()

    def moderator():
        return AuthenticatedContext(sub=str(uuid.uuid4()), role="MODERATOR", sid="s")

    async def scenario():
        resolver_db, dismisser_db = session_factory(), session_factory()
        dismisser_db.execute(text("SET lock_timeout = '3s'"))
        holding = asyncio.Event()

        async def slow_clear(_user_id):
            holding.set()
            await asyncio.sleep(0.5)

        try:
            with patch("app.routers.reports.clear_review", new=slow_clear):
                resolver = asyncio.create_task(resolve_case(target, moderator(), resolver_db))
                await holding.wait()
                dismisser = asyncio.create_task(
                    dismiss_report(report_id, moderator(), dismisser_db)
                )
                return await asyncio.gather(resolver, dismisser, return_exceptions=True)
        finally:
            resolver_db.close()
            dismisser_db.close()

    resolved, dismissed = asyncio.run(scenario())

    assert resolved.resolvedCount == 1
    assert isinstance(dismissed, HTTPException) and dismissed.status_code == 409


def test_resolver_mientras_se_descarta_no_frena_el_event_loop(session_factory):
    """El orden inverso: un descarte de la ultima pendiente tiene el lock y llama a Identity.

    dismiss_report toma el mismo lock que resolve_case antes de la fila y lo
    sostiene durante clear_review. Si el resolve esperara ese lock bloqueando
    el loop, el descarte nunca terminaria su await. El lock_timeout hace que
    ese caso falle a los 3 s en vez de colgar el test.
    """
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy import text

    from app.routers.reports import dismiss_report, resolve_case

    target = uuid.uuid4()
    setup = session_factory()
    report = Report(reporter_id=uuid.uuid4(), reported_id=target, reason=ReportReason.SPAM)
    setup.add(report)
    setup.commit()
    report_id = report.id
    setup.close()

    def moderator():
        return AuthenticatedContext(sub=str(uuid.uuid4()), role="MODERATOR", sid="s")

    async def scenario():
        dismisser_db, resolver_db = session_factory(), session_factory()
        resolver_db.execute(text("SET lock_timeout = '3s'"))
        holding = asyncio.Event()
        cleared = []

        async def slow_clear(user_id):
            cleared.append(user_id)
            holding.set()
            await asyncio.sleep(0.5)

        try:
            with patch("app.routers.reports.clear_review", new=slow_clear):
                dismisser = asyncio.create_task(
                    dismiss_report(report_id, moderator(), dismisser_db)
                )
                await asyncio.wait_for(holding.wait(), timeout=3)
                resolver = asyncio.create_task(resolve_case(target, moderator(), resolver_db))
                results = await asyncio.gather(dismisser, resolver, return_exceptions=True)
                return results, cleared
        finally:
            dismisser_db.close()
            resolver_db.close()

    (dismissed, resolved), cleared = asyncio.run(scenario())

    assert dismissed.status == ReportStatus.DISMISSED
    # La unica pendiente quedo descartada: el resolve ya no encuentra nada, y
    # la revision la saco el descarte.
    assert isinstance(resolved, HTTPException) and resolved.status_code == 404
    assert cleared == [str(target)]
