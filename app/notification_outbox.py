import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models import NotificationOutbox

FOLLOW_ACCEPTED = "social.follow.accepted"


def record_follow_accepted(
    db: Session,
    follower_id: uuid.UUID | str,
    followee_id: uuid.UUID | str,
    now: datetime | None = None,
) -> None:
    """Deja en el outbox que `followee_id` ganó un seguidor (H1, udesa-x#45).

    No hace commit: tiene que confirmarse junto con el follow que lo origina,
    así no hay follow sin evento ni evento sin follow.
    """
    moment = now or datetime.now(UTC)
    db.add(
        NotificationOutbox(
            event_id=uuid.uuid4(),
            event_type=FOLLOW_ACCEPTED,
            actor_id=uuid.UUID(str(follower_id)),
            recipient_id=uuid.UUID(str(followee_id)),
            occurred_at=moment,
            attempts=0,
            next_attempt_at=moment,
            sent_at=None,
        )
    )
