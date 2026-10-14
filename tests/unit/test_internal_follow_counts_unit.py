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


def test_devuelve_seguidores_y_seguidos_del_usuario(monkeypatch):
    user_id = uuid.uuid4()
    db = MagicMock()
    calls = []

    def fake_follow_counts(session, requested_id):
        calls.append((session, requested_id))
        return FollowCounts(followers=7, following=3)

    monkeypatch.setattr(internal_module, "follow_counts", fake_follow_counts)

    result = user_follow_counts(user_id, db)

    assert result == {"followers": 7, "following": 3}
    assert calls == [(db, user_id)]
