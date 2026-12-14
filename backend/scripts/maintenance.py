"""Preview retention by default. Apply and/or run periodically only when requested."""
import argparse
import logging
import time

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.retention_service import process_pending_files, purge_expired
from app.services.schedule_outbox_service import deliver_schedule_notifications

logger = logging.getLogger(__name__)


def run_cleanup(apply: bool):
    with SessionLocal() as db:
        counts = purge_expired(db)
        if apply:
            db.commit()
            counts["files"] = process_pending_files(db)
        else:
            db.rollback()
        logger.info("%s %s", "applied" if apply else "preview", counts)
        return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Commit expired data removal")
    parser.add_argument("--worker", action="store_true", help="Run cleanup hourly and retry pending pushes every minute")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if not args.worker:
        run_cleanup(args.apply)
        return
    if not args.apply:
        parser.error("--worker requires --apply")
    next_cleanup = 0.0
    while True:
        if time.monotonic() >= next_cleanup:
            try:
                run_cleanup(True)
                next_cleanup = time.monotonic() + 3600
            except Exception:
                logger.exception("Cleanup failed, retrying in one minute")
        if settings.LANGGRAPH_SCHEDULE_ENABLED:
            try:
                deliver_schedule_notifications()
            except Exception:
                logger.exception("Schedule delivery failed, retrying in one minute")
        time.sleep(60)


if __name__ == "__main__":
    main()
