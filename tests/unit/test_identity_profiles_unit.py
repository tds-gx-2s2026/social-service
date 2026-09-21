import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from app.identity_profiles import assert_user_exists, get_profiles_batch


def _response(status_code: int, payload=None):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def _client_returning(response):
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=response)
    client.get = AsyncMock(return_value=response)
    return client


def test_lista_vacia_no_llama_a_identity():
    # El contrato de Identity exige @NotEmpty: pedirle cero ids seria un 400.
    with patch("app.identity_profiles.httpx.AsyncClient") as client:
        assert asyncio.run(get_profiles_batch([])) == {}

    client.assert_not_called()


def test_devuelve_perfiles_indexados_por_id():
    user_id = str(uuid.uuid4())
    payload = [
        {
            "id": user_id,
            "username": "@ana",
            "displayName": "Ana",
            "avatarUrl": "http://x/a.png",
            "isPrivate": False,
        }
    ]

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, payload)),
        ),
    ):
        profiles = asyncio.run(get_profiles_batch([user_id]))

    assert profiles[user_id]["username"] == "@ana"


def test_id_en_mayusculas_se_resuelve_igual():
    # El dict se indexa por la forma canonica de Python: si se guardara el string
    # crudo, un id en mayusculas desde Identity dejaria la lista entera vacia.
    user_id = uuid.uuid4()
    payload = [
        {
            "id": str(user_id).upper(),
            "username": "@ana",
            "displayName": "Ana",
            "avatarUrl": None,
            "isPrivate": False,
        }
    ]

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, payload)),
        ),
    ):
        profiles = asyncio.run(get_profiles_batch([str(user_id)]))

    assert profiles[str(user_id)]["username"] == "@ana"


def test_perfil_sin_username_se_descarta_sin_romper_el_batch():
    # Antes esto era un 503: una fila rota de Identity dejaba al usuario sin la
    # unica pantalla desde la que puede desbloquear. Ahora se cae solo esa fila,
    # que para el llamador es indistinguible de un id que Identity omite.
    bueno, roto = uuid.uuid4(), uuid.uuid4()
    payload = [
        {
            "id": str(bueno),
            "username": "@ana",
            "displayName": "Ana",
            "avatarUrl": None,
            "isPrivate": False,
        },
        {"id": str(roto)},
    ]

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, payload)),
        ),
    ):
        profiles = asyncio.run(get_profiles_batch([str(bueno), str(roto)]))

    assert set(profiles) == {str(bueno)}


def test_todas_las_entradas_malformadas_devuelven_dict_vacio():
    user_id = str(uuid.uuid4())

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, [{"id": user_id}, "basura"])),
        ),
    ):
        assert asyncio.run(get_profiles_batch([user_id])) == {}


def test_id_no_parseable_se_descarta():
    user_id = str(uuid.uuid4())
    payload = [
        {
            "id": "no-es-un-uuid",
            "username": "@ana",
            "displayName": "Ana",
            "avatarUrl": None,
            "isPrivate": False,
        }
    ]

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, payload)),
        ),
    ):
        assert asyncio.run(get_profiles_batch([user_id])) == {}


def test_payload_que_no_es_lista_es_503():
    # Una respuesta que ni siquiera es una lista no deja nada parcial que salvar.
    user_id = str(uuid.uuid4())

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(200, {"users": []})),
        ),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(get_profiles_batch([user_id]))

    assert error.value.status_code == 503


def test_respuesta_no_json_es_503():
    user_id = str(uuid.uuid4())
    response = _response(200)
    response.json.side_effect = ValueError("no json")

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(response),
        ),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(get_profiles_batch([user_id]))

    assert error.value.status_code == 503


def test_status_no_200_es_503():
    user_id = str(uuid.uuid4())

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.identity_profiles.httpx.AsyncClient",
            return_value=_client_returning(_response(500)),
        ),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(get_profiles_batch([user_id]))

    assert error.value.status_code == 503


def test_identity_caido_es_503():
    user_id = str(uuid.uuid4())
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(side_effect=httpx.RequestError("boom"))

    with (
        patch("app.identity_profiles.auth.INTERNAL_API_KEY", "key"),
        patch("app.identity_profiles.httpx.AsyncClient", return_value=client),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(get_profiles_batch([user_id]))

    assert error.value.status_code == 503


def test_assert_user_exists_propaga_404():
    # El seam es app.auth: assert_user_exists delega en get_user_privacy y la
    # llamada HTTP sale de ese modulo, no de identity_profiles.
    with (
        patch("app.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.auth.httpx.AsyncClient",
            return_value=_client_returning(_response(404)),
        ),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(assert_user_exists(str(uuid.uuid4())))

    assert error.value.status_code == 404


def test_assert_user_exists_acepta_200():
    with (
        patch("app.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.auth.httpx.AsyncClient",
            return_value=_client_returning(_response(200, {"isPrivate": False})),
        ),
    ):
        assert asyncio.run(assert_user_exists(str(uuid.uuid4()))) is None


def test_assert_user_exists_transporte_falla_es_503():
    # Delega a get_user_privacy que maneja httpx.RequestError y devuelve 503.
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(side_effect=httpx.RequestError("boom"))

    with (
        patch("app.auth.INTERNAL_API_KEY", "key"),
        patch("app.auth.httpx.AsyncClient", return_value=client),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(assert_user_exists(str(uuid.uuid4())))

    assert error.value.status_code == 503


def test_assert_user_exists_respuesta_500_es_503():
    # Delega a get_user_privacy que convierte respuestas no-200/no-404 en 503.
    with (
        patch("app.auth.INTERNAL_API_KEY", "key"),
        patch(
            "app.auth.httpx.AsyncClient",
            return_value=_client_returning(_response(500)),
        ),
        pytest.raises(HTTPException) as error,
    ):
        asyncio.run(assert_user_exists(str(uuid.uuid4())))

    assert error.value.status_code == 503
