"""
Unit tests para POST /reports/{user_id}, GET /admin/reports y el cliente de
moderacion de Identity (#133), y para casos, descartar y resolver (#163).

Mismo aislamiento que test_blocks_unit.py: sesion de DB -> MagicMock, llamadas
a Identity -> unittest.mock.patch, y los handlers se llaman directo.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from app.auth import AuthenticatedContext
from app.identity_moderation import clear_review, mark_under_review
from app.models import Report, ReportReason, ReportStatus
from app.routers.reports import (
    PAGE_SIZE,
    REVIEW_THRESHOLD,
    create_report,
    dismiss_report,
    list_pending_reports,
    list_report_cases,
    require_moderator,
    resolve_case,
)
from app.schemas import ReportCreate

SPAM = ReportCreate(reason=ReportReason.SPAM)


def _context(user_id: uuid.UUID, role: str = "USER") -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role=role, sid="session")


def _db(duplicate=None, pending_reporters: int = 1) -> MagicMock:
    db = MagicMock()
    chain = db.query.return_value.filter.return_value
    chain.first.return_value = duplicate
    chain.scalar.return_value = pending_reporters

    def _simulate_refresh(obj):
        obj.id = obj.id or uuid.uuid4()
        obj.created_at = obj.created_at or datetime.now(UTC)

    db.refresh.side_effect = _simulate_refresh
    return db


def _patches(review: AsyncMock | None = None):
    return (
        patch("app.routers.reports.assert_user_exists", new=AsyncMock()),
        patch("app.routers.reports.mark_under_review", new=review or AsyncMock()),
    )


def _run_create(target, reporter, db, review=None):
    exists, under_review = _patches(review)
    with exists as identity, under_review as moderation:
        result = asyncio.run(create_report(target, SPAM, _context(reporter), db))
    return result, identity, moderation


# --- create_report ---------------------------------------------------------


def test_denunciarse_a_si_mismo_devuelve_400():
    user_id = uuid.uuid4()
    db = MagicMock()

    with pytest.raises(HTTPException) as caught:
        asyncio.run(create_report(user_id, SPAM, _context(user_id), db))

    assert caught.value.status_code == 400
    db.query.assert_not_called()


def test_denuncia_nueva_persiste_motivo_y_no_pone_en_revision():
    reporter, target = uuid.uuid4(), uuid.uuid4()
    db = _db(pending_reporters=1)

    result, identity, moderation = _run_create(target, reporter, db)

    identity.assert_awaited_once_with(str(target))
    added = db.add.call_args.args[0]
    assert isinstance(added, Report)
    assert (added.reporter_id, added.reported_id, added.reason) == (
        reporter,
        target,
        ReportReason.SPAM,
    )
    assert result is added
    moderation.assert_not_awaited()
    db.commit.assert_called_once()
    # El lock del usuario denunciado se toma antes de leer duplicados.
    lock_sql = str(db.execute.call_args.args[0])
    assert "pg_advisory_xact_lock" in lock_sql
    assert db.execute.call_args.args[1] == {"key": f"report-target:{target}"}


def test_misma_denuncia_dentro_de_24_horas_devuelve_409():
    reporter, target = uuid.uuid4(), uuid.uuid4()
    db = _db(duplicate=(uuid.uuid4(),))

    with pytest.raises(HTTPException) as caught:
        _run_create(target, reporter, db)

    assert caught.value.status_code == 409
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_debajo_del_umbral_no_llama_a_identity_para_revision():
    db = _db(pending_reporters=REVIEW_THRESHOLD - 1)

    _, _, moderation = _run_create(uuid.uuid4(), uuid.uuid4(), db)

    moderation.assert_not_awaited()


def test_al_llegar_al_umbral_pone_la_cuenta_en_revision_antes_de_confirmar():
    target = uuid.uuid4()
    db = _db(pending_reporters=REVIEW_THRESHOLD)
    order = []
    review = AsyncMock(side_effect=lambda _id: order.append("review"))
    db.commit.side_effect = lambda: order.append("commit")

    _run_create(target, uuid.uuid4(), db, review)

    review.assert_awaited_once_with(str(target))
    assert order == ["review", "commit"]


def test_si_identity_no_confirma_la_revision_la_denuncia_se_revierte():
    db = _db(pending_reporters=REVIEW_THRESHOLD + 2)
    review = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    with pytest.raises(HTTPException) as caught:
        _run_create(uuid.uuid4(), uuid.uuid4(), db, review)

    assert caught.value.status_code == 503
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


# --- require_moderator -----------------------------------------------------


@pytest.mark.parametrize("role", ["MODERATOR", "SUPERADMIN"])
def test_moderador_y_superadmin_pueden_listar(role):
    context = _context(uuid.uuid4(), role)
    assert asyncio.run(require_moderator(context)) is context


def test_usuario_comun_no_puede_listar_denuncias():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(require_moderator(_context(uuid.uuid4())))
    assert caught.value.status_code == 403


# --- list_pending_reports --------------------------------------------------


def _reports(n: int) -> list[Report]:
    base = datetime(2026, 10, 1, tzinfo=UTC)
    return [
        Report(
            id=uuid.uuid4(),
            reporter_id=uuid.uuid4(),
            reported_id=uuid.uuid4(),
            reason=ReportReason.HARASSMENT,
            created_at=base - timedelta(minutes=i),
        )
        for i in range(n)
    ]


def test_listado_sin_mas_paginas_no_devuelve_cursor():
    rows = _reports(2)
    db = MagicMock()
    chain = db.query.return_value.filter.return_value
    chain.order_by.return_value.limit.return_value.all.return_value = rows

    response = asyncio.run(list_pending_reports(None, _context(uuid.uuid4(), "MODERATOR"), db))

    assert [item.id for item in response.items] == [row.id for row in rows]
    assert response.items[0].reporterId == rows[0].reporter_id
    assert response.items[0].reason == ReportReason.HARASSMENT
    assert response.nextCursor is None


def test_listado_con_mas_paginas_devuelve_cursor_y_lo_acepta():
    rows = _reports(PAGE_SIZE + 1)
    db = MagicMock()
    first = db.query.return_value.filter.return_value
    first.order_by.return_value.limit.return_value.all.return_value = rows

    response = asyncio.run(list_pending_reports(None, _context(uuid.uuid4(), "SUPERADMIN"), db))

    assert len(response.items) == PAGE_SIZE
    assert response.nextCursor is not None

    second = first.filter.return_value
    second.order_by.return_value.limit.return_value.all.return_value = []
    page_two = asyncio.run(
        list_pending_reports(response.nextCursor, _context(uuid.uuid4(), "SUPERADMIN"), db)
    )
    assert page_two.items == []
    assert page_two.nextCursor is None


# --- mark_under_review -----------------------------------------------------


class _FakeClient:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers):
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        return self.response


def _run_review(client: _FakeClient, api_key: str = "key"):
    with (
        patch("app.identity_moderation.httpx.AsyncClient", return_value=client),
        patch("app.auth.INTERNAL_API_KEY", api_key),
        patch("app.auth.IDENTITY_SERVICE_URL", "http://identity"),
    ):
        asyncio.run(mark_under_review("abc"))


def test_mark_under_review_llama_al_endpoint_interno_con_api_key():
    client = _FakeClient(httpx.Response(204))

    _run_review(client)

    assert client.calls == [
        ("http://identity/internal/users/abc/under-review", {"X-Internal-Api-Key": "key"})
    ]


@pytest.mark.parametrize(
    ("client", "api_key", "status"),
    [
        (_FakeClient(httpx.Response(204)), "", 503),
        (_FakeClient(error=httpx.ConnectError("down")), "key", 503),
        (_FakeClient(httpx.Response(404)), "key", 404),
        (_FakeClient(httpx.Response(500)), "key", 503),
        (_FakeClient(httpx.Response(200)), "key", 503),
    ],
)
def test_mark_under_review_falla_cerrado(client, api_key, status):
    with pytest.raises(HTTPException) as caught:
        _run_review(client, api_key)
    assert caught.value.status_code == status


# --- clear_review ----------------------------------------------------------


def _run_clear(client: _FakeClient, api_key: str = "key"):
    with (
        patch("app.identity_moderation.httpx.AsyncClient", return_value=client),
        patch("app.auth.INTERNAL_API_KEY", api_key),
        patch("app.auth.IDENTITY_SERVICE_URL", "http://identity"),
    ):
        asyncio.run(clear_review("abc"))


def test_clear_review_llama_al_endpoint_interno_con_api_key():
    client = _FakeClient(httpx.Response(204))

    _run_clear(client)

    assert client.calls == [
        ("http://identity/internal/users/abc/review-cleared", {"X-Internal-Api-Key": "key"})
    ]


@pytest.mark.parametrize("status", [204, 404])
def test_clear_review_acepta_204_y_404(status):
    # D11: un 404 de Identity es "nada que reactivar" y el caso se cierra igual.
    _run_clear(_FakeClient(httpx.Response(status)))


@pytest.mark.parametrize(
    ("client", "api_key"),
    [
        (_FakeClient(httpx.Response(204)), ""),
        (_FakeClient(error=httpx.ConnectError("down")), "key"),
        (_FakeClient(httpx.Response(500)), "key"),
        (_FakeClient(httpx.Response(200)), "key"),
    ],
)
def test_clear_review_falla_cerrado(client, api_key):
    with pytest.raises(HTTPException) as caught:
        _run_clear(client, api_key)
    assert caught.value.status_code == 503


# --- list_report_cases -------------------------------------------------------


def _group(reported: uuid.UUID, reporters: int, last: datetime) -> SimpleNamespace:
    return SimpleNamespace(reported_id=reported, reporter_count=reporters, last_reported_at=last)


def _cases_db(groups, reports) -> MagicMock:
    db = MagicMock()
    grouped = db.query.return_value.filter.return_value.group_by.return_value
    grouped.order_by.return_value.offset.return_value.limit.return_value.all.return_value = groups
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = reports
    return db


def test_casos_sin_mas_paginas_arma_conteos_y_motivos():
    target = uuid.uuid4()
    reports = _reports(3)
    for report, reason in zip(
        reports, (ReportReason.SPAM, ReportReason.SPAM, ReportReason.IMPERSONATION)
    ):
        report.reported_id, report.reason = target, reason
    db = _cases_db([_group(target, 3, reports[0].created_at)], reports)

    response = asyncio.run(list_report_cases(0, _context(uuid.uuid4(), "MODERATOR"), db))

    assert (response.page, response.hasNext) == (0, False)
    case = response.items[0]
    assert (case.reporterCount, case.reportCount) == (3, 3)
    assert case.reasons == {ReportReason.SPAM: 2, ReportReason.IMPERSONATION: 1}
    assert [r.id for r in case.reports] == [r.id for r in reports]


def test_casos_con_mas_paginas_recorta_y_marca_has_next():
    now = datetime(2026, 10, 1, tzinfo=UTC)
    groups = [_group(uuid.uuid4(), 1, now) for _ in range(PAGE_SIZE + 1)]
    db = _cases_db(groups, [])

    response = asyncio.run(list_report_cases(1, _context(uuid.uuid4(), "SUPERADMIN"), db))

    assert len(response.items) == PAGE_SIZE
    assert (response.page, response.hasNext) == (1, True)


def test_casos_pagina_vacia_no_consulta_las_denuncias():
    db = _cases_db([], [])

    response = asyncio.run(list_report_cases(7, _context(uuid.uuid4(), "MODERATOR"), db))

    assert response.items == []
    assert (response.page, response.hasNext) == (7, False)
    assert db.query.call_count == 1


# --- dismiss_report ----------------------------------------------------------


def _dismiss_db(report, remaining: int = 1) -> MagicMock:
    db = MagicMock()
    db.get.return_value = report
    chain = db.query.return_value.filter.return_value
    chain.with_for_update.return_value.populate_existing.return_value.one.return_value = report
    chain.scalar.return_value = remaining
    return db


def _pending(reported: uuid.UUID, status: ReportStatus = ReportStatus.PENDING) -> Report:
    return Report(
        id=uuid.uuid4(),
        reporter_id=uuid.uuid4(),
        reported_id=reported,
        reason=ReportReason.SPAM,
        status=status,
    )


def _run_dismiss(report_id, moderator, db, clear=None):
    clear = clear or AsyncMock()
    with patch("app.routers.reports.clear_review", new=clear):
        result = asyncio.run(dismiss_report(report_id, _context(moderator, "MODERATOR"), db))
    return result, clear


def test_descartar_marca_la_denuncia_y_confirma():
    moderator = uuid.uuid4()
    report = _pending(uuid.uuid4())
    db = _dismiss_db(report)

    result, _ = _run_dismiss(report.id, moderator, db)

    assert result is report
    assert report.status == ReportStatus.DISMISSED
    assert report.resolved_at is not None
    assert report.resolved_by == moderator
    db.commit.assert_called_once()


def test_descartar_toma_el_lock_del_usuario_antes_que_la_fila():
    report = _pending(uuid.uuid4())
    db = _dismiss_db(report)

    _run_dismiss(report.id, uuid.uuid4(), db)

    assert db.execute.call_args.args[1] == {"key": f"report-target:{report.reported_id}"}
    calls = [name for name, _args, _kwargs in db.mock_calls]
    assert calls.index("execute") < calls.index("query().filter().with_for_update")


def test_descartar_la_ultima_pendiente_saca_la_revision():
    report = _pending(uuid.uuid4())
    db = _dismiss_db(report, remaining=0)
    order = []
    clear = AsyncMock(side_effect=lambda _id: order.append("clear"))
    db.commit.side_effect = lambda: order.append("commit")

    result, _ = _run_dismiss(report.id, uuid.uuid4(), db, clear)

    assert result.status == ReportStatus.DISMISSED
    clear.assert_awaited_once_with(str(report.reported_id))
    assert order == ["clear", "commit"]


def test_descartar_con_otras_pendientes_no_llama_a_identity():
    report = _pending(uuid.uuid4())
    db = _dismiss_db(report, remaining=2)

    _, clear = _run_dismiss(report.id, uuid.uuid4(), db)

    clear.assert_not_awaited()
    db.commit.assert_called_once()


def test_descartar_la_ultima_si_identity_falla_no_descarta():
    report = _pending(uuid.uuid4())
    db = _dismiss_db(report, remaining=0)
    clear = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    with pytest.raises(HTTPException) as caught:
        _run_dismiss(report.id, uuid.uuid4(), db, clear)

    assert caught.value.status_code == 503
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("own", "status", "expected"),
    [
        (None, None, 404),
        (True, ReportStatus.PENDING, 403),
        (False, ReportStatus.RESOLVED, 409),
        (False, ReportStatus.DISMISSED, 409),
    ],
)
def test_descartar_rechaza_sin_cambiar_nada(own, status, expected):
    moderator = uuid.uuid4()
    report = None if own is None else _pending(moderator if own else uuid.uuid4(), status)
    db = _dismiss_db(report)

    with pytest.raises(HTTPException) as caught:
        _run_dismiss(uuid.uuid4(), moderator, db)

    assert caught.value.status_code == expected
    db.commit.assert_not_called()


# --- resolve_case ------------------------------------------------------------


def _resolve_db(updated: int) -> MagicMock:
    db = MagicMock()
    db.query.return_value.filter.return_value.update.return_value = updated
    return db


def _run_resolve(target, moderator, db, clear=None):
    clear = clear or AsyncMock()
    with patch("app.routers.reports.clear_review", new=clear):
        result = asyncio.run(resolve_case(target, _context(moderator, "SUPERADMIN"), db))
    return result, clear


def test_resolver_cierra_las_pendientes_y_reactiva_antes_de_confirmar():
    target, moderator = uuid.uuid4(), uuid.uuid4()
    db = _resolve_db(3)
    order = []
    clear = AsyncMock(side_effect=lambda _id: order.append("clear"))
    db.commit.side_effect = lambda: order.append("commit")

    result, _ = _run_resolve(target, moderator, db, clear)

    assert (result.reportedId, result.resolvedCount) == (target, 3)
    clear.assert_awaited_once_with(str(target))
    assert order == ["clear", "commit"]
    assert db.execute.call_args.args[1] == {"key": f"report-target:{target}"}
    values = db.query.return_value.filter.return_value.update.call_args.args[0]
    assert values[Report.status] == ReportStatus.RESOLVED
    assert values[Report.resolved_by] == moderator


def test_resolver_caso_propio_devuelve_403_sin_tocar_la_base():
    moderator = uuid.uuid4()
    db = MagicMock()

    with pytest.raises(HTTPException) as caught:
        _run_resolve(moderator, moderator, db)

    assert caught.value.status_code == 403
    db.execute.assert_not_called()
    db.query.assert_not_called()


def test_resolver_sin_pendientes_devuelve_404_y_no_llama_a_identity():
    db = _resolve_db(0)
    clear = AsyncMock()

    with pytest.raises(HTTPException) as caught:
        _run_resolve(uuid.uuid4(), uuid.uuid4(), db, clear)

    assert caught.value.status_code == 404
    db.rollback.assert_called_once()
    clear.assert_not_awaited()


def test_resolver_si_identity_no_confirma_se_revierte():
    db = _resolve_db(2)
    clear = AsyncMock(side_effect=HTTPException(status_code=503, detail="down"))

    with pytest.raises(HTTPException) as caught:
        _run_resolve(uuid.uuid4(), uuid.uuid4(), db, clear)

    assert caught.value.status_code == 503
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
