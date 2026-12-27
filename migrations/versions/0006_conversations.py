"""Fence overlapping dialogue work and duplicate ordinals inside a conversation."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("""CREATE UNIQUE INDEX one_active_reply ON resources ((data->>'conversation_id'))
           WHERE kind='turns' AND data->>'state' IN ('queued','running')""")
    sql("""CREATE UNIQUE INDEX one_ordinal_per_thread ON resources
           ((data->>'conversation_id'), (meta->>'sequence'))
           WHERE kind='turns' AND data->>'purpose'='dialogue'""")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    if sql("SELECT 1 FROM resources WHERE kind='conversations' LIMIT 1").first():
        raise RuntimeError("Roll back only on an isolated pre-dialogue copy")
    sql("DROP INDEX one_ordinal_per_thread")
    sql("DROP INDEX one_active_reply")
