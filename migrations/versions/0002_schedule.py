"""Enforce canonical UTC occurrence uniqueness across schedule revisions."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""CREATE UNIQUE INDEX schedule_instant ON resources
        ((data->>'schedule_id'),(data->>'scheduled_at')) WHERE kind='occurrences'""")


def downgrade():
    op.execute("DROP INDEX schedule_instant")
