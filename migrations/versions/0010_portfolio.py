"""Opt-in portfolio controls. Preserve existing grants, conversations and work."""

from alembic import op

revision = "0010"
down_revision = "0009"


def _drain():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind IN ('runs','turns') AND data->>'state' IN ('queued','running')) OR
           (kind='_attempts' AND data->>'state'='dispatching') OR
           (kind='_m2_calls' AND data->>'state'='reserved') LIMIT 1""").first():
        raise RuntimeError("Drain active work and metered calls before changing portfolio support")
    return sql


def upgrade():
    sql = _drain()
    sql("""CREATE UNIQUE INDEX signal_open_basis ON resources ((data->>'basis'))
           WHERE kind='signals' AND data->>'state'='open'""")
    sql("DELETE FROM views")


def downgrade():
    sql = _drain()
    if sql("""SELECT 1 FROM resources WHERE
           kind IN ('mandates','signals','facets','disclosures','retrievals','recipes','licenses','invocations')
           OR (kind='participations' AND data ? 'role')
           OR (kind='delegations' AND data ? 'choice')
           OR (kind IN ('intakes','proposals') AND meta->'draft'->'orchestration'
               ?| array['spawn','hold','weight','summary','retrieval_id']) LIMIT 1""").first():
        raise RuntimeError("Preserve coordination and disclosure history. Restore an isolated backup.")
    sql("DROP INDEX signal_open_basis")
    sql("DELETE FROM views")
