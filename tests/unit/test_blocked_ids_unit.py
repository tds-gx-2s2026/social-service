"""
Unit tests para GET /internal/users/{viewer_id}/blocked-ids.

Mismo aislamiento que el resto de tests/unit: sesion de DB -> MagicMock. El
comportamiento contra Postgres real ya esta cubierto en
tests/integration/test_blocked_ids.py; esto pinea la logica de armado del set
bidireccional y el recorte contra una sesion mockeada.
"""

import uuid
from unittest.mock import MagicMock

from app.routers import internal as internal_module
from app.routers.internal import blocked_ids


def _stub_rows(db: MagicMock, rows: list[tuple[uuid.UUID, uuid.UUID]]) -> None:
    chain = db.query.return_value.filter.return_value.order_by.return_value.limit.return_value
    chain.all.return_value = rows


def test_arma_el_set_bidireccional_sin_duplicar_un_bloqueo_mutuo():
    viewer = uuid.uuid4()
    blocked_by_viewer = uuid.uuid4()
    blocker_of_viewer = uuid.uuid4()
    mutual = uuid.uuid4()
    db = MagicMock()
    _stub_rows(
        db,
        [
            (viewer, blocked_by_viewer),
            (blocker_of_viewer, viewer),
            # Bloqueo mutuo: dos filas para el mismo id, tiene que resolver a uno solo.
            (viewer, mutual),
            (mutual, viewer),
        ],
    )

    result = blocked_ids(viewer, db)

    assert set(result["blockedIds"]) == {
        str(blocked_by_viewer),
        str(blocker_of_viewer),
        str(mutual),
    }
    assert result["truncated"] is False


def test_sin_bloqueos_devuelve_lista_vacia():
    db = MagicMock()
    _stub_rows(db, [])

    result = blocked_ids(uuid.uuid4(), db)

    assert result == {"blockedIds": [], "truncated": False}


def test_pasado_el_tope_trunca_y_avisa(monkeypatch):
    # Se baja el tope para no tener que fabricar miles de filas: lo que se
    # verifica es el recorte y el flag, no el numero exacto de MAX_BLOCKED_IDS.
    monkeypatch.setattr(internal_module, "MAX_BLOCKED_IDS", 2)
    viewer = uuid.uuid4()
    others = [uuid.uuid4() for _ in range(3)]
    db = MagicMock()
    _stub_rows(db, [(viewer, other) for other in others])

    result = blocked_ids(viewer, db)

    assert len(result["blockedIds"]) == 2
    assert set(result["blockedIds"]) < {str(other) for other in others}
    assert result["truncated"] is True
