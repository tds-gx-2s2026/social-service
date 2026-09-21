import asyncio
import uuid

import httpx
import pytest
from fastapi import HTTPException

from app import auth, identity_profiles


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


def _mock_profile_client(monkeypatch, response):
    client = FakeAsyncClient(response)
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(identity_profiles.httpx, "AsyncClient", lambda **_kwargs: client)
    return client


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
    user_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    payload = [
        {
            "id": user_ids[0],
            "username": "@uno",
            "displayName": "Uno",
            "avatarUrl": "http://a/1.png",
        },
        {"id": user_ids[1], "username": "@dos", "displayName": "Dos", "avatarUrl": None},
    ]
    client = _mock_profile_client(monkeypatch, httpx.Response(200, json=payload))

    result = asyncio.run(identity_profiles.get_profiles_batch(user_ids))

    assert result == {user_ids[0]: payload[0], user_ids[1]: payload[1]}
    assert client.request == (
        f"{auth.IDENTITY_SERVICE_URL}/internal/users/profiles",
        {
            "json": {"ids": user_ids},
            "headers": {"X-Internal-Api-Key": "service-secret"},
        },
    )


def test_get_profiles_batch_normaliza_el_id_de_identity(monkeypatch):
    user_id = uuid.uuid4()
    payload = [
        {
            "id": str(user_id).upper(),
            "username": "@uno",
            "displayName": "Uno",
            "avatarUrl": None,
        }
    ]
    _mock_profile_client(monkeypatch, httpx.Response(200, json=payload))

    result = asyncio.run(identity_profiles.get_profiles_batch([str(user_id)]))

    assert result == {str(user_id): payload[0]}


def test_get_profiles_batch_omite_ids_que_identity_no_devuelve(monkeypatch):
    user_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    payload = [{"id": user_ids[0], "username": "@uno", "displayName": "Uno", "avatarUrl": None}]
    _mock_profile_client(monkeypatch, httpx.Response(200, json=payload))

    result = asyncio.run(identity_profiles.get_profiles_batch(user_ids))

    assert list(result) == [user_ids[0]]


def test_get_profiles_batch_falla_cerrado_sin_api_key(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")

    with pytest.raises(HTTPException) as error:
        asyncio.run(identity_profiles.get_profiles_batch([str(uuid.uuid4())]))

    assert error.value.status_code == 503


@pytest.mark.parametrize("response", [httpx.Response(500), httpx.Response(200, content=b"no-json")])
def test_get_profiles_batch_responde_503_si_identity_falla(response, monkeypatch):
    _mock_profile_client(monkeypatch, response)

    with pytest.raises(HTTPException) as error:
        asyncio.run(identity_profiles.get_profiles_batch([str(uuid.uuid4())]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_identity_no_esta_disponible(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(
        identity_profiles.httpx, "AsyncClient", lambda **_kwargs: FailingAsyncClient()
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(identity_profiles.get_profiles_batch([str(uuid.uuid4())]))

    assert error.value.status_code == 503


def test_get_profiles_batch_responde_503_si_la_respuesta_no_es_una_lista(monkeypatch):
    _mock_profile_client(monkeypatch, httpx.Response(200, json={"unexpected": "shape"}))

    with pytest.raises(HTTPException) as error:
        asyncio.run(identity_profiles.get_profiles_batch([str(uuid.uuid4())]))

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({}, id="sin-id"),
        pytest.param({"username": "@sin-id"}, id="sin-id-con-username"),
        pytest.param("no-es-un-objeto", id="item-no-objeto"),
    ],
)
def test_get_profiles_batch_descarta_items_sin_identidad(entry, monkeypatch):
    _mock_profile_client(monkeypatch, httpx.Response(200, json=[entry]))

    result = asyncio.run(identity_profiles.get_profiles_batch([str(uuid.uuid4())]))

    assert result == {}


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"username": None}, id="username-no-string"),
        pytest.param({"displayName": None}, id="displayname-nulo"),
        pytest.param({"avatarUrl": 7}, id="avatarurl-no-string"),
    ],
)
def test_get_profiles_batch_descarta_un_perfil_invalido_sin_tumbar_el_batch(overrides, monkeypatch):
    good_id = str(uuid.uuid4())
    bad_id = str(uuid.uuid4())
    good = {"id": good_id, "username": "@ok", "displayName": "Ok", "avatarUrl": None}
    bad = {"id": bad_id, "username": "@bad", "displayName": "Bad", "avatarUrl": None}
    bad.update(overrides)
    _mock_profile_client(monkeypatch, httpx.Response(200, json=[good, bad]))

    result = asyncio.run(identity_profiles.get_profiles_batch([good_id, bad_id]))

    assert result == {good_id: good}
