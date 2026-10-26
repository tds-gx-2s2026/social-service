import asyncio
from unittest.mock import patch

from app import main


async def _never_ends(*_args):
    await asyncio.Event().wait()


async def test_con_url_y_api_key_arranca_el_envio_del_outbox_y_lo_corta_al_apagar(monkeypatch):
    monkeypatch.setattr(main, "NOTIFICATION_SERVICE_URL", "http://notification-service:8000")
    monkeypatch.setattr(main.auth, "INTERNAL_API_KEY", "clave")
    with patch.object(main.notification_dispatcher, "run_forever", side_effect=_never_ends) as run:
        async with main.lifespan(main.app):
            await asyncio.sleep(0)
            run.assert_called_once()


async def test_sin_url_no_arranca_y_los_eventos_esperan(monkeypatch):
    monkeypatch.setattr(main, "NOTIFICATION_SERVICE_URL", "")
    monkeypatch.setattr(main.auth, "INTERNAL_API_KEY", "clave")
    with patch.object(main.notification_dispatcher, "run_forever") as run:
        async with main.lifespan(main.app):
            pass

    run.assert_not_called()
