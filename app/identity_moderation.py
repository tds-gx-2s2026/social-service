import httpx
from fastapi import HTTPException

from app import auth


async def _post_internal(path: str) -> httpx.Response:
    """POST a un endpoint interno de Identity con la clave de servicio.

    Falla cerrada antes de mirar el status: sin clave configurada o sin
    respuesta de Identity, 503. Interpretar el status queda para el llamador.
    """
    # Se lee en cada llamada, no en import time: los tests parchean el modulo.
    if not auth.INTERNAL_API_KEY:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )

    try:
        async with httpx.AsyncClient(timeout=auth.IDENTITY_SERVICE_TIMEOUT_MS / 1000) as client:
            return await client.post(
                f"{auth.IDENTITY_SERVICE_URL}{path}",
                headers={"X-Internal-Api-Key": auth.INTERNAL_API_KEY},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Identity service unavailable")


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
    response = await _post_internal(f"/internal/users/{user_id}/under-review")

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="User not found")

    if response.status_code != 204:
        raise HTTPException(status_code=503, detail="Identity service unavailable")


async def clear_review(user_id: str) -> None:
    """Pide a Identity que saque la cuenta de UNDER_REVIEW al resolver el caso (#163, D6).

    Es idempotente: si la cuenta no estaba en revision (suspendida, activa o
    eliminada) Identity responde 204 sin cambios. Un 404 (no existe la fila)
    tambien es exito (D11): no hay nada que reactivar y el caso igual tiene
    que poder cerrarse.

    Cualquier otra respuesta se trata como falla: el llamador revierte el
    cierre en vez de dejar el caso resuelto con la cuenta todavia expulsada.
    """
    response = await _post_internal(f"/internal/users/{user_id}/review-cleared")

    if response.status_code not in (204, 404):
        raise HTTPException(status_code=503, detail="Identity service unavailable")
