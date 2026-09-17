import os
import uuid

import httpx

IDENTITY_URL = os.environ.get("IDENTITY_SERVICE_URL", "http://localhost:8080").rstrip("/")
MAILHOG_URL = os.environ.get("MAIL_SERVICE_URL", "http://localhost:8025").rstrip("/")


def create_verified_user() -> dict:
    """Registra un usuario nuevo, lo verifica via MailHog, y devuelve
    su id y un access_token real emitido por identity-service."""
    unique = uuid.uuid4().hex[:10]
    email = f"test-{unique}@udesax.com"
    username = f"@t{unique}"[:15]
    password = "TestPass123!"

    register_response = httpx.post(
        f"{IDENTITY_URL}/auth/register",
        json={
            "email": email,
            "password": password,
            "username": username,
            "displayName": "Test User",
            "termsAccepted": True,
        },
    )
    register_response.raise_for_status()

    token = _fetch_verification_token(email)

    verify_response = httpx.post(f"{IDENTITY_URL}/auth/verify-email", params={"token": token})
    verify_response.raise_for_status()

    login_response = httpx.post(
        f"{IDENTITY_URL}/auth/login",
        json={"identifier": email, "password": password},
    )
    login_response.raise_for_status()
    login_body = login_response.json()

    return {
        "email": email,
        "access_token": login_body["accessToken"],
    }


def _fetch_verification_token(email: str) -> str:
    import quopri

    response = httpx.get(
        f"{MAILHOG_URL}/api/v2/search",
        params={"kind": "to", "query": email},
    )
    if response.status_code == 404:
        # Desarrollo local usa Mailpit; CI levanta MailHog. Mailpit expone una API
        # distinta pero el snippet contiene completo el link de verificación.
        mailpit_response = httpx.get(f"{MAILHOG_URL}/api/v1/messages")
        mailpit_response.raise_for_status()
        messages = mailpit_response.json().get("messages", [])
        message = next(
            (
                item
                for item in messages
                if any(recipient.get("Address") == email for recipient in item.get("To", []))
            ),
            None,
        )
        if message is None:
            raise RuntimeError(f"No se encontro mail de verificacion para {email}")
        body = message.get("Snippet", "")
    else:
        response.raise_for_status()
        items = response.json()["items"]
        if not items:
            raise RuntimeError(f"No se encontro mail de verificacion para {email}")
        raw_body = items[0]["Content"]["Body"]
        body = quopri.decodestring(raw_body).decode("utf-8")

    marker = "token="
    if marker not in body:
        raise RuntimeError(f"El mail de verificacion para {email} no contiene token")
    start = body.index(marker) + len(marker)
    end = body.find("\n", start)
    return body[start : end if end != -1 else None].strip()


def decode_user_id(access_token: str) -> str:
    """Extrae el claim 'sub' del JWT sin verificar la firma (solo para tests)."""
    import base64
    import json

    payload_segment = access_token.split(".")[1]
    padding = "=" * (-len(payload_segment) % 4)
    decoded = base64.urlsafe_b64decode(payload_segment + padding)
    return json.loads(decoded)["sub"]
