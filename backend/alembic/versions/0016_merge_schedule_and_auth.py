"""Join the independent graph and session histories without rewriting deployed revisions."""
revision = "0016_merge_schedule_auth"
down_revision = ("0015_elder_sessions", "0013_schedule_graph")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
