"""
Unit tests para GET /internal/users/{user_id}/follow-counts (udesa-x#53).

El detalle de usuario del Backoffice muestra la cantidad de seguidores; identity
la pide por esta ruta con la API key interna. El conteo en si ya esta cubierto
en test_follow_counts_source.py: aca se pinea el contrato de la respuesta.
"""

import uuid
from unittest.mock import MagicMock

from app.follow_counts import FollowCounts
from app.routers import internal as internal_module
from app.routers.internal import user_follow_counts
from app.schemas import FollowCountsResponse


def test_devuelve_seguidores_y_seguidos_del_usuario(monkeypatch):
    user_id = uuid.uuid4()
    db = MagicMock()
    calls = []

    def fake_follow_counts(session, requested_id):
        calls.append((session, requested_id))
        return FollowCounts(followers=7, following=3)

    monkeypatch.setattr(internal_module, "follow_counts", fake_follow_counts)

    result = user_follow_counts(user_id, db)

    assert result == FollowCountsResponse(followers=7, following=3)
    assert calls == [(db, user_id)]


def test_la_ruta_declara_el_modelo_de_respuesta():
    # El contrato queda en el OpenAPI y FastAPI valida la salida, como en el perfil.
    route = next(r for r in internal_module.router.routes if r.path.endswith("/follow-counts"))

    assert route.response_model is FollowCountsResponse
