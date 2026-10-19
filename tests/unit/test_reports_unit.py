"""
Unit tests para POST /reports/{user_id}, GET /admin/reports y el cliente de
moderacion de Identity (#133).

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
from app.identity_moderation import mark_under_review
from app.models import Report, ReportReason
from app.routers.reports import (
    PAGE_SIZE,
    REVIEW_THRESHOLD,
    create_report,
    list_pending_reports,
    list_report_cases,
    require_moderator,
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
