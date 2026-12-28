"""Preserve existing approvals. No execution authority is inferred during upgrade."""

from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind IN ('runs','turns') AND data->>'state' IN ('queued','running')) OR
           (kind='_attempts' AND data->>'state'='dispatching') OR
           (kind='_m2_calls' AND data->>'state'='reserved') LIMIT 1""").first():
        raise RuntimeError("Drain active runs, turns and metered calls before upgrading to 1.5")
    sql("""CREATE UNIQUE INDEX work_team_id ON resources ((data->>'team_id'))
           WHERE kind='applications' AND data ? 'team_id'""")
    sql("DELETE FROM views")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind='applications' AND data ? 'team_id') OR
           (kind IN ('intakes','proposals') AND meta->'draft' ? 'orchestration') OR
           (kind='connections' AND data->>'model'='gpt-5.4-nano-2026-03-17') LIMIT 1""").first():
        raise RuntimeError("Preserve execution grants and receipts. Use an isolated pre-upgrade copy.")
    sql("DROP INDEX work_team_id")
    sql("DELETE FROM views")
