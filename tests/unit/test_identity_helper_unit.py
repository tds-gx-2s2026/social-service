from unittest.mock import patch

import httpx

from tests.integration.identity_helper import _fetch_verification_token


def response(status: int, body: dict) -> httpx.Response:
    return httpx.Response(
        status,
        json=body,
        request=httpx.Request("GET", "http://mail.test"),
    )


def test_lee_el_token_desde_mailhog():
    with patch(
        "tests.integration.identity_helper.httpx.get",
        return_value=response(
            200,
            {"items": [{"Content": {"Body": "Verify: http://app/verify?token=3Dabc-123\n"}}]},
        ),
    ):
        assert _fetch_verification_token("ana@example.com") == "abc-123"


def test_usa_mailpit_como_fallback_local():
    with patch(
        "tests.integration.identity_helper.httpx.get",
        side_effect=[
            response(404, {}),
            response(
                200,
                {
                    "messages": [
                        {
                            "To": [{"Address": "ana@example.com"}],
                            "Snippet": "Verificá: http://app/verify?token=mailpit-456",
                        }
                    ]
                },
            ),
        ],
    ):
        assert _fetch_verification_token("ana@example.com") == "mailpit-456"
