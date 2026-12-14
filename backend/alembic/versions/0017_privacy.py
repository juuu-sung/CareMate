"""Consent history, guardian access decisions, file cleanup and checkpoint ownership."""
from alembic import op
import sqlalchemy as sa

revision = "0017_privacy"
down_revision = "0016_merge_schedule_auth"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "privacy_consents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.String, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope", sa.String(32), nullable=False),
        sa.Column("granted", sa.Boolean, nullable=False),
        sa.Column("policy_version", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_consent_subject_scope", "privacy_consents", ["user_id", "scope", "id"])
    op.create_table(
        "privacy_access_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("elder_user_id", sa.String, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("guardian_user_id", sa.String, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("resource", sa.String(80), nullable=False),
        sa.Column("allowed", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_access_subject_time", "privacy_access_events", ["elder_user_id", "created_at"])
    op.create_index("ix_access_expiry", "privacy_access_events", ["created_at"])
    op.create_table("privacy_pending_files", sa.Column("image_path", sa.String, primary_key=True))
    op.create_table(
        "schedule_graph_threads",
        sa.Column("thread_id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String, sa.ForeignKey("schedule_graph_sessions.session_id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_graph_session_threads", "schedule_graph_threads", ["session_id"])
    op.execute("""INSERT INTO schedule_graph_threads (thread_id, session_id, created_at)
                  SELECT thread_id, session_id, updated_at FROM schedule_graph_sessions""")


def downgrade():
    for table in ("schedule_graph_threads", "privacy_pending_files", "privacy_access_events", "privacy_consents"):
        op.drop_table(table)
