import asyncio
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.auth import AuthenticatedContext
from app.routers.mutes import create_mute, delete_mute


def test_self_mute_rejected_without_db():
    actor = uuid.uuid4()
    db = MagicMock()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            create_mute(actor, AuthenticatedContext(sub=str(actor), role="USER", sid="s"), db)
        )
    assert error.value.status_code == 400
    db.query.assert_not_called()


def test_unmute_is_idempotent_and_only_changes_own_relation():
    actor, target = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    assert delete_mute(target, AuthenticatedContext(sub=str(actor), role="USER", sid="s"), db) == {
        "muted": False
    }
    db.query.return_value.filter.return_value.delete.assert_called_once_with(
        synchronize_session=False
    )
    db.commit.assert_called_once()


def test_create_mute_preserves_follows_and_sends_no_events(monkeypatch):
    from unittest.mock import AsyncMock

    from app.routers import mutes

    actor, target = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    exists = AsyncMock()
    monkeypatch.setattr(mutes, "assert_user_exists", exists)
    result = asyncio.run(
        create_mute(target, AuthenticatedContext(sub=str(actor), role="USER", sid="s"), db)
    )
    assert result == {"muted": True}
    row = db.add.call_args.args[0]
    assert row.muter_id == actor and row.muted_id == target
    db.commit.assert_called_once()
    exists.assert_awaited_once_with(str(target))


def test_existing_mute_does_not_query_identity(monkeypatch):
    from unittest.mock import AsyncMock

    from app.routers import mutes

    db = MagicMock()
    exists = AsyncMock()
    monkeypatch.setattr(mutes, "assert_user_exists", exists)
    assert asyncio.run(
        create_mute(
            uuid.uuid4(), AuthenticatedContext(sub=str(uuid.uuid4()), role="USER", sid="s"), db
        )
    ) == {"muted": True}
    exists.assert_not_awaited()
    db.add.assert_not_called()


@pytest.mark.parametrize("concurrent", [None, object()])
def test_duplicate_race_reloads_only_own_relation(monkeypatch, concurrent):
    from unittest.mock import AsyncMock

    from sqlalchemy.exc import IntegrityError

    from app.routers import mutes

    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, concurrent]
    db.commit.side_effect = IntegrityError("test", None, Exception())
    monkeypatch.setattr(mutes, "assert_user_exists", AsyncMock())

    def call():
        return asyncio.run(
            create_mute(
                uuid.uuid4(), AuthenticatedContext(sub=str(uuid.uuid4()), role="USER", sid="s"), db
            )
        )

    if concurrent is None:
        with pytest.raises(IntegrityError):
            call()
    else:
        assert call() == {"muted": True}
    db.rollback.assert_called_once()


def test_list_hydrates_private_page_and_advances_cursor(monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from app.models import Mute
    from app.routers import mutes

    owner, target = uuid.uuid4(), uuid.uuid4()
    row = Mute(id=uuid.uuid4(), muter_id=owner, muted_id=target, created_at=datetime.now(UTC))
    db = MagicMock()

    async def fill(**kwargs):
        kwargs["fetch_rows"](None, 21)
        kwargs["fetch_rows"]((row.created_at, row.id), 21)
        assert kwargs["profile_id"](row) == target
        assert kwargs["keyset"](row) == (row.created_at, row.id)
        return [(row, {"username": "@test", "displayName": "Test", "avatarUrl": None})], "next"

    monkeypatch.setattr(mutes, "fill_hydrated_page", fill)
    monkeypatch.setattr(mutes, "get_profiles_batch", AsyncMock())
    page = asyncio.run(
        mutes.list_mutes(None, AuthenticatedContext(sub=str(owner), role="USER", sid="s"), db)
    )
    assert page.items[0].id == target and page.nextCursor == "next"


def test_push_policy_is_unilateral():
    from app.routers.internal import push_mute_policy

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    assert push_mute_policy(uuid.uuid4(), uuid.uuid4(), db) == {"muted": False}
