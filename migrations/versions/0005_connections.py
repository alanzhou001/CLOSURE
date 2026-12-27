"""One conservative reservation per stable work ID, independent of browser sessions."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("""CREATE UNIQUE INDEX one_connection_name ON resources ((data->>'alias'))
           WHERE kind='connections'""")
    sql("""CREATE UNIQUE INDEX one_work_charge ON resources ((data->>'work_id'))
           WHERE kind='_m2_calls' AND data->>'work_id' IS NOT NULL""")
    sql("""CREATE INDEX calls_per_connection ON resources ((data->>'connection_id'))
           WHERE kind='turns'""")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    if sql("SELECT 1 FROM resources WHERE kind IN ('connections','turns') LIMIT 1").first():
        raise RuntimeError("Retain this copy and reconcile model charges before rollback")
    sql("DROP INDEX calls_per_connection")
    sql("DROP INDEX one_work_charge")
    sql("DROP INDEX one_connection_name")
