"""One bounded delivery pass; run periodically when the pilot is deployed."""
from app.services.schedule_outbox_service import deliver_schedule_notifications


if __name__ == "__main__":
    deliver_schedule_notifications()
