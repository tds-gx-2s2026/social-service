import hmac
import os
from dataclasses import dataclass

import httpx
from dotenv import load_dotenv
from fastapi import Header, HTTPException

# Sin esto, estas constantes se leen con os.environ.get antes de que .env se
# cargue: este módulo se importa antes que app.database (que es quien hace
# load_dotenv()) en app/routers/follows.py, así que sin esta línea todas las
# variables de acá abajo quedan pisadas por sus defaults hardcodeados.
load_dotenv()

IDENTITY_SERVICE_URL = os.environ.get("IDENTITY_SERVICE_URL", "http://localhost:8080").rstrip("/")
IDENTITY_SERVICE_TIMEOUT_MS = int(os.environ.get("IDENTITY_SERVICE_TIMEOUT_MS", "2000"))
INTERNAL_API_KEY = os.environ.get("INTERNAL_API_KEY", "").strip()


@dataclass
class AuthenticatedContext:
    sub: str
    role: str
    sid: str


async def get_current_user(
    authorization: str | None = Header(default=None),
) -> AuthenticatedContext:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")

    access_token = authorization.removeprefix("Bearer ")
    timeout = IDENTITY_SERVICE_TIMEOUT_MS / 1000

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{IDENTITY_SERVICE_URL}/auth/validate",
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    if response.status_code == 401:
        raise HTTPException(status_code=401, detail="Invalid or expired access token")

    if response.status_code != 200:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    if not _is_valid_context(payload):
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    return AuthenticatedContext(sub=payload["sub"], role=payload["role"], sid=payload["sid"])


def _is_valid_context(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    return all(
        isinstance(payload.get(field), str) and payload.get(field, "").strip()
        for field in ("sub", "role", "sid")
    )


async def verify_internal_service(
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
) -> None:
    """Exige que el llamante presente la misma API key interna que usan los servicios entre si."""
    if not INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )

    if not x_internal_api_key or not hmac.compare_digest(x_internal_api_key, INTERNAL_API_KEY):
        raise HTTPException(status_code=401, detail="Missing or invalid internal API key")


async def get_user_privacy(user_id: str) -> bool:
    """Devuelve True si la cuenta de user_id es privada, False si es publica."""
    if not INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )

    timeout = IDENTITY_SERVICE_TIMEOUT_MS / 1000

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{IDENTITY_SERVICE_URL}/internal/users/{user_id}",
                headers={"X-Internal-Api-Key": INTERNAL_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="User not found")

    if response.status_code != 200:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    if not isinstance(payload, dict) or not isinstance(payload.get("isPrivate"), bool):
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    return payload["isPrivate"]


async def get_profiles_batch(user_ids: list[str]) -> dict[str, dict]:
    """Trae username/displayName/avatarUrl para varios ids en una sola llamada.

    Los ids que Identity no devuelve (cuenta suspendida/eliminada) quedan
    afuera del dict: el llamador es quien decide excluirlos del resultado.
    """
    if not INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )

    timeout = IDENTITY_SERVICE_TIMEOUT_MS / 1000

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{IDENTITY_SERVICE_URL}/internal/users/profiles",
                json={"ids": user_ids},
                headers={"X-Internal-Api-Key": INTERNAL_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    if response.status_code != 200:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    if not isinstance(payload, list):
        raise HTTPException(status_code=503, detail="Identity service returned an invalid response")

    profiles: dict[str, dict] = {}
    for entry in payload:
        if not _is_valid_profile(entry):
            raise HTTPException(
                status_code=503, detail="Identity service returned an invalid response"
            )
        profiles[entry["id"]] = entry
    return profiles


_MISSING = object()


def _is_valid_profile(entry: object) -> bool:
    """Contrato de Identity: sin estos campos el llamador no puede armar la respuesta."""
    if not isinstance(entry, dict):
        return False
    if not all(isinstance(entry.get(field), str) for field in ("id", "username", "displayName")):
        return False
    avatar_url = entry.get("avatarUrl", _MISSING)
    return avatar_url is None or isinstance(avatar_url, str)
