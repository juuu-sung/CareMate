"""Persistent schedule graph ownership, requests, executions and push outbox."""
from alembic import op

revision = "0013_schedule_graph"
down_revision = "0012_cognitive_text"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE schedule_graph_sessions (
            session_id VARCHAR PRIMARY KEY,
            owner_key VARCHAR(64) NOT NULL,
            elder_user_id VARCHAR NOT NULL REFERENCES users(id),
            requester_role VARCHAR(20) NOT NULL,
            thread_id VARCHAR(64) NOT NULL UNIQUE,
            graph_version INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE schedule_graph_requests (
            session_id VARCHAR NOT NULL REFERENCES schedule_graph_sessions(session_id),
            request_id VARCHAR NOT NULL,
            input_hash VARCHAR(64) NOT NULL,
            input_text TEXT NOT NULL,
            graph_input JSONB NOT NULL,
            response JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (session_id, request_id)
        );
        CREATE TABLE schedule_graph_executions (
            execution_id VARCHAR PRIMARY KEY,
            elder_user_id VARCHAR NOT NULL REFERENCES users(id),
            proposal JSONB NOT NULL,
            result JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE schedule_graph_outbox (
            execution_id VARCHAR PRIMARY KEY REFERENCES schedule_graph_executions(execution_id),
            elder_user_id VARCHAR NOT NULL REFERENCES users(id),
            message TEXT NOT NULL,
            delivered_at TIMESTAMPTZ,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
    """)


def downgrade():
    for table in ("schedule_graph_outbox", "schedule_graph_executions",
                  "schedule_graph_requests", "schedule_graph_sessions"):
        op.execute(f"DROP TABLE {table}")
