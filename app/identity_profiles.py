import logging
from uuid import UUID

import httpx
from fastapi import HTTPException

from app import auth

logger = logging.getLogger(__name__)

# Identity valida @Size(max = 100) sobre el body de /internal/users/profiles.
IDENTITY_BATCH_LIMIT = 100

_UNAVAILABLE = "Identity service unavailable"
_MALFORMED = "Identity service returned an invalid response"


def _require_api_key() -> str:
    # Se lee en cada llamada, no en import time: los tests parchean el modulo.
    if not auth.INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )
    return auth.INTERNAL_API_KEY


def _timeout() -> float:
    return auth.IDENTITY_SERVICE_TIMEOUT_MS / 1000


def _valid_profile(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    if not all(isinstance(entry.get(field), str) for field in ("id", "username", "displayName")):
        return False
    return entry.get("avatarUrl") is None or isinstance(entry.get("avatarUrl"), str)


def _profile_key(entry: dict) -> str | None:
    # Se indexa por la forma canonica de Python (minusculas y con guiones) y no
    # por el string crudo: los llamadores buscan con str(uuid), y un id en
    # mayusculas desde Identity haria fallar todos los lookups en silencio.
    try:
        return str(UUID(entry["id"]))
    except ValueError:
        return None


async def get_profiles_batch(user_ids: list[str]) -> dict[str, dict]:
    """Hidrata username/displayName/avatarUrl de varios ids en una sola llamada.

    Los ids que Identity omite (cuenta suspendida o eliminada) quedan afuera
    del dict: el llamador decide si los excluye o los completa con otra fila.
    Una entrada malformada se trata igual que una omitida: desde el llamador son
    indistinguibles, y tumbar el batch entero por una fila rota dejaria al
    usuario sin la unica pantalla desde la que puede desbloquear.
    """
    if not user_ids:
        return {}
    if len(user_ids) > IDENTITY_BATCH_LIMIT:
        raise ValueError(f"get_profiles_batch acepta hasta {IDENTITY_BATCH_LIMIT} ids")

    api_key = _require_api_key()

    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            response = await client.post(
                f"{auth.IDENTITY_SERVICE_URL}/internal/users/profiles",
                json={"ids": user_ids},
                headers={"X-Internal-Api-Key": api_key},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)

    if response.status_code != 200:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=503, detail=_MALFORMED)

    if not isinstance(payload, list):
        # Un payload que ni siquiera es una lista no deja nada que rescatar:
        # ahi si es una falla de respuesta completa y se propaga como 503.
        raise HTTPException(status_code=503, detail=_MALFORMED)

    profiles: dict[str, dict] = {}
    for entry in payload:
        # Validar el contrato entrada por entrada evita que el router explote
        # con un KeyError (500) al leer campos que Identity no mandó.
        if not _valid_profile(entry):
            dropped = entry.get("id") if isinstance(entry, dict) else None
            logger.warning(
                "Identity devolvio un perfil invalido en /internal/users/profiles "
                "(id=%r); se descarta la entrada",
                dropped,
            )
            continue
        key = _profile_key(entry)
        if key is None:
            logger.warning(
                "Identity devolvio un id que no es un UUID (id=%r); se descarta la entrada",
                entry["id"],
            )
            continue
        profiles[key] = entry
    return profiles


async def assert_user_exists(user_id: str) -> None:
    """404 si Identity no conoce al usuario; 503 si Identity no responde.

    Delega a get_user_privacy para la verificación HTTP ya que ambas operaciones
    consultan el mismo endpoint (/internal/users/{user_id}) con idéntica semántica
    de errores. Descarta el valor booleano de privacidad devuelto.
    """
    await auth.get_user_privacy(user_id)
