"""Keep single creation, allow one approved append per new graph revision."""

from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind IN ('runs','turns') AND data->>'state' IN ('queued','running')) OR
           (kind='_attempts' AND data->>'state'='dispatching') OR
           (kind='_m2_calls' AND data->>'state'='reserved') LIMIT 1""").first():
        raise RuntimeError("Drain active runs, turns and dispatches before upgrading to 1.4")
    sql("DROP INDEX applied_project_id")
    sql("""CREATE UNIQUE INDEX applied_project_id ON resources ((data->>'project_id'))
           WHERE kind='applications' AND COALESCE(data->>'operation','create') <> 'append'""")
    sql("""CREATE UNIQUE INDEX applied_graph_revision ON resources
           ((data->>'project_id'), (data->>'graph_revision')) WHERE kind='applications'""")
    sql("DELETE FROM views")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind='intakes' AND (data->'source' ? 'thread_version' OR data ? 'target_id')) OR
           (kind='applications' AND data ? 'operation') LIMIT 1""").first():
        raise RuntimeError("Preserve conversation approvals. Restore an isolated 1.3 copy instead.")
    sql("DROP INDEX applied_graph_revision")
    sql("DROP INDEX applied_project_id")
    sql("""CREATE UNIQUE INDEX applied_project_id ON resources ((data->>'project_id'))
           WHERE kind='applications'""")
    sql("DELETE FROM views")
