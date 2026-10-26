import asyncio
import uuid
from unittest.mock import MagicMock

from app.routers.internal import accept_all_pending


def test_aceptar_pendientes_actualiza_estados_en_una_transaccion():
    target = uuid.uuid4()
    accepted = [uuid.uuid4(), uuid.uuid4()]
    db = MagicMock()
    # Un solo UPDATE ... WHERE status = 'PENDING' RETURNING follower_id.
    db.execute.return_value.scalars.return_value.all.return_value = accepted

    result = asyncio.run(accept_all_pending(str(target), db))

    assert result == {"accepted": 2}
    db.execute.assert_called_once()
    assert db.commit.call_count == 1


def test_aceptar_sin_pendientes_confirma_sin_mutaciones_adicionales():
    db = MagicMock()
    db.execute.return_value.scalars.return_value.all.return_value = []

    result = asyncio.run(accept_all_pending(str(uuid.uuid4()), db))

    assert result == {"accepted": 0}
    db.commit.assert_called_once()
