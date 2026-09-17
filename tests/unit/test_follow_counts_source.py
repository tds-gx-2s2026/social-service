import uuid
from unittest.mock import MagicMock

from app.follow_counts import FollowCounts, FollowPairCounts, follow_counts, follow_pair_counts


def test_deriva_seguidores_y_seguidos_de_las_relaciones_aceptadas():
    db = MagicMock()
    db.query.return_value.one.return_value = (7, 3)

    result = follow_counts(db, uuid.uuid4())

    assert result == FollowCounts(followers=7, following=3)
    db.query.return_value.one.assert_called_once()


def test_deriva_ambos_contadores_de_unfollow_en_una_sola_sentencia():
    db = MagicMock()
    db.query.return_value.one.return_value = (3, 7)

    result = follow_pair_counts(db, uuid.uuid4(), uuid.uuid4())

    assert result == FollowPairCounts(viewer_following=3, target_followers=7)
    db.query.return_value.one.assert_called_once()
