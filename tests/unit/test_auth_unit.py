"""
Unit tests para app/auth.py (get_current_user, get_user_privacy, verify_internal_service).

Aislamiento: se reemplaza httpx.AsyncClient (el colaborador real que le
habla a Identity) por un Stub controlado (FakeResponse + AsyncMock), para
probar cada rama de decision sin red real ni Identity real.
"""

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException

from app import auth
from app.auth import get_current_user, get_user_privacy, verify_internal_service


class FakeResponse:
    """Stub de una respuesta HTTP: devuelve valores fijos, sin logica propia."""

    def __init__(self, status_code, json_data=None, raise_json_error=False):
        self.status_code = status_code
        self._json_data = json_data
        self._raise_json_error = raise_json_error

    def json(self):
        if self._raise_json_error:
            raise ValueError("invalid json")
        return self._json_data


def _mock_client(response=None, raise_error=None):
    mock_client = AsyncMock()
    if raise_error is not None:
        mock_client.post.side_effect = raise_error
        mock_client.get.side_effect = raise_error
    else:
        mock_client.post.return_value = response
        mock_client.get.return_value = response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False
    return mock_client


@pytest.fixture(autouse=True)
def configured_internal_api_key(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "unit-test-internal-api-key")


async def test_get_current_user_sin_header_falla_401():
    # Arrange: no se envia header de autorizacion
    # Act
    with pytest.raises(HTTPException) as exc:
        await get_current_user(authorization=None)
    # Assert
    assert exc.value.status_code == 401


async def test_get_current_user_header_sin_bearer_falla_401():
    # Arrange: header presente pero sin el prefijo Bearer
    # Act
    with pytest.raises(HTTPException) as exc:
        await get_current_user(authorization="Token abc")
    # Assert
    assert exc.value.status_code == 401


async def test_get_current_user_identity_no_disponible_503():
    # Arrange: Identity no responde (timeout/conexion rechazada)
    stub_client = _mock_client(raise_error=httpx.RequestError("down"))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_current_user(authorization="Bearer token123")

    # Assert
    assert exc.value.status_code == 503


async def test_get_current_user_token_invalido_401():
    # Arrange: Identity responde 401 (token invalido o vencido)
    stub_client = _mock_client(response=FakeResponse(status_code=401))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_current_user(authorization="Bearer token123")

    # Assert
    assert exc.value.status_code == 401


async def test_get_current_user_respuesta_no_200_503():
    # Arrange: Identity responde con un error inesperado del servidor
    stub_client = _mock_client(response=FakeResponse(status_code=500))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_current_user(authorization="Bearer token123")

    # Assert
    assert exc.value.status_code == 503


async def test_get_current_user_json_invalido_503():
    # Arrange: Identity responde 200 pero con un cuerpo no parseable
    stub_client = _mock_client(response=FakeResponse(status_code=200, raise_json_error=True))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_current_user(authorization="Bearer token123")

    # Assert
    assert exc.value.status_code == 503


async def test_get_current_user_payload_incompleto_503():
    # Arrange: Identity responde 200 pero le faltan campos requeridos
    stub_client = _mock_client(response=FakeResponse(status_code=200, json_data={"sub": "abc"}))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_current_user(authorization="Bearer token123")

    # Assert
    assert exc.value.status_code == 503


async def test_get_current_user_payload_valido():
    # Arrange: Identity responde 200 con un payload completo y valido
    stub_client = _mock_client(
        response=FakeResponse(
            status_code=200,
            json_data={"sub": "user-1", "role": "USER", "sid": "sid-1"},
        )
    )

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        context = await get_current_user(authorization="Bearer token123")

    # Assert
    assert context.sub == "user-1"
    assert context.role == "USER"
    assert context.sid == "sid-1"


async def test_get_user_privacy_identity_no_disponible_503():
    # Arrange: Identity no responde
    stub_client = _mock_client(raise_error=httpx.RequestError("down"))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    # Assert
    assert exc.value.status_code == 503


async def test_get_user_privacy_usuario_no_encontrado_404():
    # Arrange: Identity responde que el usuario no existe
    stub_client = _mock_client(response=FakeResponse(status_code=404))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    # Assert
    assert exc.value.status_code == 404


async def test_get_user_privacy_respuesta_no_200_503():
    # Arrange: Identity responde con un error inesperado del servidor
    stub_client = _mock_client(response=FakeResponse(status_code=500))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    # Assert
    assert exc.value.status_code == 503


async def test_get_user_privacy_json_invalido_503():
    # Arrange: Identity responde 200 pero con un cuerpo no parseable
    stub_client = _mock_client(response=FakeResponse(status_code=200, raise_json_error=True))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    # Assert
    assert exc.value.status_code == 503


async def test_get_user_privacy_payload_sin_campo_503():
    # Arrange: Identity responde 200 pero sin el campo isPrivate
    stub_client = _mock_client(response=FakeResponse(status_code=200, json_data={"id": "user-1"}))

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    # Assert
    assert exc.value.status_code == 503


@pytest.mark.parametrize("invalid_is_private", [None, 0, 1, "", "false", [], {}])
async def test_get_user_privacy_is_private_no_booleano_503(invalid_is_private):
    stub_client = _mock_client(
        response=FakeResponse(
            status_code=200,
            json_data={"id": "user-1", "isPrivate": invalid_is_private},
        )
    )

    with patch("httpx.AsyncClient", return_value=stub_client):
        with pytest.raises(HTTPException) as exc:
            await get_user_privacy("user-1")

    assert exc.value.status_code == 503


async def test_get_user_privacy_devuelve_true():
    # Arrange: Identity responde que la cuenta es privada
    stub_client = _mock_client(
        response=FakeResponse(status_code=200, json_data={"isPrivate": True})
    )

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        result = await get_user_privacy("user-1")

    # Assert
    assert result is True


async def test_verify_internal_service_sin_header_falla_401():
    # Arrange: no se envia X-Internal-Api-Key
    # Act
    with pytest.raises(HTTPException) as exc:
        await verify_internal_service(x_internal_api_key=None)
    # Assert
    assert exc.value.status_code == 401


async def test_verify_internal_service_key_incorrecta_falla_401():
    # Arrange: se envia una key que no coincide con la configurada
    # Act
    with pytest.raises(HTTPException) as exc:
        await verify_internal_service(x_internal_api_key="clave-equivocada")
    # Assert
    assert exc.value.status_code == 401


async def test_verify_internal_service_sin_key_configurada_falla_cerrado_503(monkeypatch):
    # Arrange: el servicio no tiene INTERNAL_API_KEY configurada
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")

    # Act
    with pytest.raises(HTTPException) as exc:
        await verify_internal_service(x_internal_api_key="cualquier-cosa")

    # Assert
    assert exc.value.status_code == 503


async def test_verify_internal_service_key_correcta_no_lanza():
    # Arrange / Act: no debe lanzar cuando la key coincide con la configurada
    await verify_internal_service(x_internal_api_key="unit-test-internal-api-key")


async def test_get_user_privacy_devuelve_false():
    # Arrange: Identity responde que la cuenta es publica
    stub_client = _mock_client(
        response=FakeResponse(status_code=200, json_data={"isPrivate": False})
    )

    # Act
    with patch("httpx.AsyncClient", return_value=stub_client):
        result = await get_user_privacy("user-1")

    # Assert
    assert result is False
