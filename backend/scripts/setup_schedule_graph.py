"""Run after alembic upgrade head: python -m scripts.setup_schedule_graph."""
from app.core.database import engine
from app.services.schedule_graph_service import setup_schedule_checkpoints


if __name__ == "__main__":
    setup_schedule_checkpoints(engine)
    print("Schedule graph checkpoints are ready.")
