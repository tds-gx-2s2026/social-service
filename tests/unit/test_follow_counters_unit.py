import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

from app.models import Follow, FollowStatus
from app.routers.internal import accept_all_pending


def test_aceptar_pendientes_actualiza_estados_en_una_transaccion():
    target = uuid.uuid4()
    pending = [
        Follow(
            id=uuid.uuid4(),
            follower_id=uuid.uuid4(),
            followee_id=target,
            status=FollowStatus.PENDING,
            created_at=datetime.now(UTC),
        ),
        Follow(
            id=uuid.uuid4(),
            follower_id=uuid.uuid4(),
            followee_id=target,
            status=FollowStatus.PENDING,
            created_at=datetime.now(UTC),
        ),
    ]
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = pending

    result = asyncio.run(accept_all_pending(str(target), db))

    assert result == {"accepted": 2}
    assert all(follow.status == FollowStatus.ACCEPTED for follow in pending)
    assert all(follow.accepted_at is not None for follow in pending)
    assert db.commit.call_count == 1


def test_aceptar_sin_pendientes_confirma_sin_mutaciones_adicionales():
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = []

    result = asyncio.run(accept_all_pending(str(uuid.uuid4()), db))

    assert result == {"accepted": 0}
    db.commit.assert_called_once()
