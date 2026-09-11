import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.models import Block, Follow, FollowStatus, UserStats
from app.routers.profiles import profile_social


def test_perfil_publico_expone_contadores_y_permite_posts():
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    accepted = Follow(
        follower_id=viewer,
        followee_id=target,
        status=FollowStatus.ACCEPTED,
    )
    stats = UserStats(user_id=target, followers_count=7, following_count=3)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, accepted]
    db.get.return_value = stats

    with patch("app.routers.profiles.get_user_privacy", new=AsyncMock(return_value=False)):
        result = asyncio.run(profile_social(target, _context(viewer), db))

    assert result.followersCount == 7
    assert result.followingCount == 3
    assert result.viewerFollowStatus == "ACCEPTED"
    assert result.canViewPosts is True


def test_perfil_privado_no_seguido_oculta_posts():
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, None]
    db.get.return_value = None

    with patch("app.routers.profiles.get_user_privacy", new=AsyncMock(return_value=True)):
        result = asyncio.run(profile_social(target, _context(viewer), db))

    assert result.viewerFollowStatus == "NONE"
    assert result.canViewPosts is False
    assert result.followersCount == 0
    assert result.followingCount == 0


def test_el_dueño_siempre_puede_ver_sus_posts():
    user_id = uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    db.get.return_value = None

    with patch("app.routers.profiles.get_user_privacy", new=AsyncMock(return_value=True)):
        result = asyncio.run(profile_social(user_id, _context(user_id), db))

    assert result.viewerFollowStatus == "SELF"
    assert result.canViewPosts is True


def test_follow_pendiente_no_habilita_posts_privados():
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    pending = Follow(follower_id=viewer, followee_id=target, status=FollowStatus.PENDING)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, pending]
    db.get.return_value = None

    with patch("app.routers.profiles.get_user_privacy", new=AsyncMock(return_value=True)):
        result = asyncio.run(profile_social(target, _context(viewer), db))

    assert result.viewerFollowStatus == "PENDING"
    assert result.canViewPosts is False


def test_un_bloqueo_responde_404_sin_consultar_privacidad():
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = Block(
        blocker_id=viewer, blocked_id=target
    )
    privacy = AsyncMock(return_value=False)

    with patch("app.routers.profiles.get_user_privacy", new=privacy):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(profile_social(target, _context(viewer), db))

    assert caught.value.status_code == 404
    privacy.assert_not_awaited()


def _context(user_id: uuid.UUID):
    from app.auth import AuthenticatedContext

    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")
