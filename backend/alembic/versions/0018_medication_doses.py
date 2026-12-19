"""Keep intake history attached to the same schedule across time changes."""
from alembic import op
import sqlalchemy as sa

revision = "0018_medication_doses"
down_revision = "0017_privacy"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("medications", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.add_column("medication_logs", sa.Column(
        "medication_id", sa.Uuid(), sa.ForeignKey("medications.id", ondelete="SET NULL")))
    # Never guess a dose for an ambiguous legacy entry.
    op.execute("""
        WITH candidates AS (
            SELECT l.id, m.id AS dose_id, count(*) OVER (PARTITION BY l.id) AS matches
            FROM medication_logs l JOIN medications m
              ON l.senior_user_id = m.senior_user_id AND l.medication_name = m.name
             AND m.active AND (l.time_scope = to_char(m.scheduled_time, 'HH24:MI')
                 OR coalesce(l.time_scope, '') IN ('', '지금', '오늘'))
        )
        UPDATE medication_logs l SET medication_id = c.dose_id
        FROM candidates c WHERE l.id = c.id AND c.matches = 1
    """)
    op.create_index("ix_medication_log_dose_time", "medication_logs", ["medication_id", "recorded_at"])


def downgrade():
    op.drop_index("ix_medication_log_dose_time", table_name="medication_logs")
    op.drop_column("medication_logs", "medication_id")
    op.drop_column("medications", "deleted_at")
