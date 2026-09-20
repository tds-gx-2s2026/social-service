import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from app.cursors import decode_cursor, encode_cursor


def test_cursor_ida_y_vuelta_conserva_timestamp_e_id():
    moment = datetime(2026, 9, 20, 12, 30, 45, 123456, tzinfo=UTC)
    item_id = uuid.uuid4()

    assert decode_cursor(encode_cursor(moment, item_id)) == (moment, item_id)


def test_cursor_ausente_es_none():
    assert decode_cursor(None) is None


@pytest.mark.parametrize("cursor", ["abc", "!!!!", "", "Zm9v"])
def test_cursor_invalido_devuelve_400(cursor):
    with pytest.raises(HTTPException) as error:
        decode_cursor(cursor)

    assert error.value.status_code == 400
