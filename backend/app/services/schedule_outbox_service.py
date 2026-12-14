import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import engine as default_engine
from app.services.push_notification_service import dispatch_alert_push

logger = logging.getLogger(__name__)


def deliver_schedule_notifications(engine=None, limit=20):
    """Post-commit delivery; a periodic worker retries pending rows.

    A crash after Expo accepts a push may repeat delivery. The stable eventId
    lets recipients deduplicate it; database writes are never repeated here.
    """
    engine = engine or default_engine
    for _ in range(limit):
        with Session(engine) as db, db.begin():
            row = db.execute(text("""SELECT * FROM schedule_graph_outbox
                WHERE delivered_at IS NULL AND next_attempt_at <= NOW()
                ORDER BY next_attempt_at LIMIT 1 FOR UPDATE SKIP LOCKED""")).mappings().first()
            if not row:
                return
            try:
                dispatch_alert_push(db, elder_user_id=row["elder_user_id"],
                                    alert_type="schedule_created", message=row["message"],
                                    severity="low", raise_on_error=True, event_id=row["execution_id"])
            except Exception:
                logger.exception("Schedule push deferred execution_id=%s", row["execution_id"])
                db.execute(text("""UPDATE schedule_graph_outbox SET attempts = attempts + 1,
                    next_attempt_at = NOW() + INTERVAL '1 minute' WHERE execution_id = :id"""),
                    {"id": row["execution_id"]})
            else:
                db.execute(text("""UPDATE schedule_graph_outbox SET attempts = attempts + 1,
                    delivered_at = NOW() WHERE execution_id = :id"""), {"id": row["execution_id"]})
