"""
Unit tests para GET /internal/users/{a}/relationship/{b} (udesa-x#135, udesa-x#108).

Sesion de DB -> MagicMock, como el resto de tests/unit. Contra Postgres real lo
cubre tests/integration/test_relationship.py.
"""

import uuid
from unittest.mock import MagicMock

import pytest

from app.routers.internal import relationship

A, B = uuid.uuid4(), uuid.uuid4()


def _db(*, block_found: bool, followers: list[uuid.UUID]) -> MagicMock:
    """`followers` son los follower_id de los follows ACCEPTED entre el par."""
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = (
        (uuid.uuid4(),) if block_found else None
    )
    db.query.return_value.filter.return_value.all.return_value = [(f,) for f in followers]
    return db


@pytest.mark.parametrize(
    ("followers", "expected"),
    [
        ([], {"mutualFollow": False, "aFollowsB": False, "bFollowsA": False}),
        ([A], {"mutualFollow": False, "aFollowsB": True, "bFollowsA": False}),
        ([B], {"mutualFollow": False, "aFollowsB": False, "bFollowsA": True}),
        ([A, B], {"mutualFollow": True, "aFollowsB": True, "bFollowsA": True}),
    ],
)
def test_informa_cada_sentido_y_mutuo_solo_con_los_dos(followers, expected):
    db = _db(block_found=False, followers=followers)

    result = relationship(A, B, db)

    assert result == {**expected, "blocked": False}


def test_informa_el_bloqueo_sin_ocultar_los_follows():
    db = _db(block_found=True, followers=[A, B])

    result = relationship(A, B, db)

    assert result == {
        "mutualFollow": True,
        "blocked": True,
        "aFollowsB": True,
        "bFollowsA": True,
    }
