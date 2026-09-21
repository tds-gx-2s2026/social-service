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

    async def post(self, url, **kwargs):
        self.request = (url, kwargs)
        return self.response


class FailingAsyncClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, **kwargs):
        raise httpx.RequestError("boom")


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


def test_get_profiles_batch_envia_api_key_y_los_ids_pedidos(monkeypatch):
    payload = [
        {"id": "user-1", "username": "@uno", "displayName": "Uno", "avatarUrl": "http://a/1.png"},
        {"id": "user-2", "username": "@dos", "displayName": "Dos", "avatarUrl": None},
    ]
    client = FakeAsyncClient(httpx.Response(200, json=payload))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    result = asyncio.run(auth.get_profiles_batch(["user-1", "user-2"]))

    assert result == {"user-1": payload[0], "user-2": payload[1]}
    assert client.request == (
        f"{auth.IDENTITY_SERVICE_URL}/internal/users/profiles",
        {
            "json": {"ids": ["user-1", "user-2"]},
            "headers": {"X-Internal-Api-Key": "service-secret"},
        },
    )


def test_get_profiles_batch_omite_ids_que_identity_no_devuelve(monkeypatch):
    payload = [{"id": "user-1", "username": "@uno", "displayName": "Uno", "avatarUrl": None}]
    client = FakeAsyncClient(httpx.Response(200, json=payload))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    result = asyncio.run(auth.get_profiles_batch(["user-1", "user-suspendido"]))

    assert list(result.keys()) == ["user-1"]


def test_get_profiles_batch_falla_cerrado_sin_api_key(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_identity_falla(monkeypatch):
    client = FakeAsyncClient(httpx.Response(500))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_identity_no_esta_disponible(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: FailingAsyncClient())

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_la_respuesta_no_es_json(monkeypatch):
    client = FakeAsyncClient(httpx.Response(200, content=b"no-es-json"))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_la_respuesta_no_es_una_lista(monkeypatch):
    client = FakeAsyncClient(httpx.Response(200, json={"unexpected": "shape"}))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_un_item_no_tiene_id(monkeypatch):
    client = FakeAsyncClient(httpx.Response(200, json=[{"username": "@sin-id"}]))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"id": "user-1", "displayName": "Uno", "avatarUrl": None}, id="sin-username"),
        pytest.param({"id": "user-1", "username": "@uno", "avatarUrl": None}, id="sin-displayname"),
        pytest.param(
            {"id": "user-1", "username": "@uno", "displayName": "Uno"}, id="sin-avatarurl"
        ),
        pytest.param(
            {"id": "user-1", "username": 42, "displayName": "Uno", "avatarUrl": None},
            id="username-no-string",
        ),
        pytest.param(
            {"id": "user-1", "username": "@uno", "displayName": None, "avatarUrl": None},
            id="displayname-nulo",
        ),
        pytest.param(
            {"id": "user-1", "username": "@uno", "displayName": "Uno", "avatarUrl": 7},
            id="avatarurl-no-string",
        ),
        pytest.param("no-es-un-objeto", id="item-no-objeto"),
    ],
)
def test_get_profiles_batch_responde_503_si_el_perfil_no_cumple_el_contrato(entry, monkeypatch):
    client = FakeAsyncClient(httpx.Response(200, json=[entry]))
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.get_profiles_batch(["user-1"]))

    assert error.value.status_code == 503
    assert error.value.detail == "Identity service returned an invalid response"
