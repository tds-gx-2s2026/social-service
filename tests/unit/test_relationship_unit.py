"""
Unit tests para GET /internal/users/{a}/relationship/{b} (udesa-x#135).

Sesion de DB -> MagicMock, como el resto de tests/unit. Contra Postgres real lo
cubre tests/integration/test_relationship.py.
"""

import uuid
from unittest.mock import MagicMock

import pytest

from app.routers.internal import relationship


def _db(*, block_found: bool, accepted_follows: int) -> MagicMock:
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = (
        (uuid.uuid4(),) if block_found else None
    )
    db.query.return_value.filter.return_value.scalar.return_value = accepted_follows
    return db


@pytest.mark.parametrize(
    ("accepted_follows", "mutual"),
    [(0, False), (1, False), (2, True)],
)
def test_solo_es_mutuo_con_un_follow_aceptado_en_cada_sentido(accepted_follows, mutual):
    db = _db(block_found=False, accepted_follows=accepted_follows)

    result = relationship(uuid.uuid4(), uuid.uuid4(), db)

    assert result == {"mutualFollow": mutual, "blocked": False}


def test_informa_el_bloqueo_sin_ocultar_el_follow_mutuo():
    db = _db(block_found=True, accepted_follows=2)

    result = relationship(uuid.uuid4(), uuid.uuid4(), db)

    assert result == {"mutualFollow": True, "blocked": True}
