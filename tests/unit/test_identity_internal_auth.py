import asyncio

import httpx
import pytest
from fastapi import HTTPException

from app import auth


class FakeAsyncClient:
    def __init__(self, response):
        self.response = response
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, **kwargs):
        self.request = (url, kwargs)
        return self.response


def test_get_user_privacy_envia_api_key_interna(monkeypatch):
    client = FakeAsyncClient(httpx.Response(200, json={"isPrivate": True}))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    result = asyncio.run(auth.get_user_privacy("user-id"))

    assert result is True
    assert client.request == (
        f"{auth.IDENTITY_SERVICE_URL}/internal/users/user-id",
        {"headers": {"X-Internal-Api-Key": "service-secret"}},
    )


def test_get_user_privacy_falla_cerrado_sin_api_key(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_user_privacy("user-id"))

    assert error.value.status_code == 503
    assert error.value.detail == "Internal service credentials are not configured"
