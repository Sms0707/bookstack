"""Delivers outbox rows: to S3 on AWS (a second Lambda emails them), to disk locally."""
import json
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Notification, User, utcnow

log = logging.getLogger(__name__)


def _publish(key: str, payload: str) -> None:
    settings = get_settings()
    if settings.notifications_bucket:
        import boto3  # provided by the Lambda runtime
        from botocore.config import Config

        client = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2}))
        client.put_object(Bucket=settings.notifications_bucket, Key=key, Body=payload.encode(),
                          ContentType="application/json")
    else:
        path = Path(settings.local_outbox_dir) / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload)


def flush_outbox(db: Session, limit: int = 100) -> int:
    """At-least-once delivery. A failure is logged and retried on the next run."""
    sent = 0
    try:
        rows = db.execute(
            select(Notification, User.email).join(User, User.id == Notification.user_id)
            .where(Notification.sent_at.is_(None)).order_by(Notification.id).limit(limit)
            .with_for_update(of=Notification, skip_locked=True)
        ).all()
        for note, email in rows:
            _publish(f"outbox/{note.id}.json",
                     json.dumps({"to": email, "subject": note.subject, "body": note.body}))
            note.sent_at = utcnow()
            sent += 1
    except Exception:
        log.exception("Notification delivery failed; will retry")
    db.commit()  # keeps the rows that were delivered
    return sent
