import httpx
from fastapi import HTTPException

from app import auth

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


async def get_profiles_batch(user_ids: list[str]) -> dict[str, dict]:
    """Hidrata username/displayName/avatarUrl de varios ids en una sola llamada.

    Los ids que Identity omite (cuenta suspendida o eliminada) quedan afuera
    del dict: el llamador decide si los excluye o los completa con otra fila.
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

    if not isinstance(payload, list) or not all(_valid_profile(entry) for entry in payload):
        # Validar el contrato completo acá evita que el router explote con un
        # KeyError (500) al leer campos que Identity no mandó.
        raise HTTPException(status_code=503, detail=_MALFORMED)

    return {entry["id"]: entry for entry in payload}


async def assert_user_exists(user_id: str) -> None:
    """404 si Identity no conoce al usuario; 503 si Identity no responde."""
    api_key = _require_api_key()

    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            response = await client.get(
                f"{auth.IDENTITY_SERVICE_URL}/internal/users/{user_id}",
                headers={"X-Internal-Api-Key": api_key},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="User not found")
    if response.status_code != 200:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)
