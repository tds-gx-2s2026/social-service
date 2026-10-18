import httpx
from fastapi import HTTPException

from app import auth


async def mark_under_review(user_id: str) -> None:
    """Pide a Identity que pase la cuenta a UNDER_REVIEW (#133, CA.2 y CA.4).

    Identity revoca en el mismo paso todas las sesiones y refresh tokens del
    usuario, y como el Gateway consulta el estado de la sesion en cada request
    (ADR 0003), el access token vigente deja de servir en el request
    siguiente. Es idempotente: una cuenta ya en revision, suspendida o
    eliminada responde 204 sin cambios.

    Cualquier respuesta que no sea 204 se trata como falla: el llamador
    revierte la denuncia en vez de dejar el umbral cumplido sin expulsion.
    """
    # Se lee en cada llamada, no en import time: los tests parchean el modulo.
    if not auth.INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )

    try:
        async with httpx.AsyncClient(timeout=auth.IDENTITY_SERVICE_TIMEOUT_MS / 1000) as client:
            response = await client.post(
                f"{auth.IDENTITY_SERVICE_URL}/internal/users/{user_id}/under-review",
                headers={"X-Internal-Api-Key": auth.INTERNAL_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Identity service unavailable")

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="User not found")

    if response.status_code != 204:
        raise HTTPException(status_code=503, detail="Identity service unavailable")
