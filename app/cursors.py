import base64
import binascii
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException


def encode_cursor(created_at: datetime, item_id: UUID) -> str:
    """Cursor keyset opaco sobre (created_at, id).

    Se pagina por keyset y no por offset: la lista de bloqueados cambia
    mientras se scrollea, y un OFFSET saltearia o repetiria filas cuando el
    usuario bloquea o desbloquea a alguien entre dos paginas.
    """
    raw = f"{created_at.isoformat()}|{item_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        timestamp, item_id = raw.split("|", 1)
        return datetime.fromisoformat(timestamp), UUID(item_id)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid cursor")
