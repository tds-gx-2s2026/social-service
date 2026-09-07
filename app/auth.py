import os
from dataclasses import dataclass

import httpx
from fastapi import Header, HTTPException

IDENTITY_SERVICE_URL = os.environ.get(
    "IDENTITY_SERVICE_URL", "http://localhost:8080"
).rstrip("/")
IDENTITY_SERVICE_TIMEOUT_MS = int(
    os.environ.get("IDENTITY_SERVICE_TIMEOUT_MS", "2000")
)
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
        raise HTTPException(
            status_code=503, detail="Identity service returned an invalid response"
        )

    if not _is_valid_context(payload):
        raise HTTPException(
            status_code=503, detail="Identity service returned an invalid response"
        )

    return AuthenticatedContext(
        sub=payload["sub"], role=payload["role"], sid=payload["sid"]
    )


def _is_valid_context(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    return all(
        isinstance(payload.get(field), str) and payload.get(field, "").strip()
        for field in ("sub", "role", "sid")
    )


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
        raise HTTPException(
            status_code=503, detail="Identity service returned an invalid response"
        )

    if not isinstance(payload, dict) or "isPrivate" not in payload:
        raise HTTPException(
            status_code=503, detail="Identity service returned an invalid response"
        )

    return bool(payload["isPrivate"])
