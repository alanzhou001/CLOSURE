"""Cut over to the 1.2 wire contract. Stop legacy services before migration."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,tokens,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
            (kind='runs' AND data->>'state' IN ('queued','running')) OR
            (kind='_attempts' AND data->>'state'='dispatching') OR
            (kind='_m2_calls' AND data->>'state'='reserved') LIMIT 1""").first():
        raise RuntimeError("Drain active work on the old service before upgrading")
    # Preserve decisions, receipts, outstanding costs and accepted files. Legacy
    # views, session tokens and unconsumed pairing materials must not survive.
    sql("UPDATE tokens SET revoked=true WHERE NOT revoked")
    sql("DELETE FROM views")
    sql("""UPDATE resources SET
        version=version+1,
        data=data || jsonb_build_object('paused',true,'live_effects',false,
           'execution_epoch',(data->>'execution_epoch')::bigint+1,
           'reason',coalesce(data->>'reason','Contract upgrade. Re-pair and verify before resuming.')),
        meta=meta || jsonb_build_object('instance_epoch',gen_random_uuid()::text,
            'auth_epoch',(meta->>'auth_epoch')::bigint+1)
        WHERE kind='system'""")
    sql("""UPDATE resources SET
        version=version+1,
        data=data || '{"trust_class":"business"}'::jsonb,
        meta=(meta - 'pending_gateway') || jsonb_build_object('bound',false,
             'credential_epoch',(meta->>'credential_epoch')::bigint+1)
        WHERE kind='workers'""")
    sql("""UPDATE resources SET version=version+1,
           data=data || jsonb_build_object('revoked_at',to_char(clock_timestamp() AT TIME ZONE 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
           WHERE kind='_claims' AND data->>'revoked_at' IS NULL""")


def downgrade():
    if op.get_bind().exec_driver_sql("SELECT 1 FROM resources LIMIT 1").first():
        raise RuntimeError("Keep the current ledger. Roll back using a pinned, isolated legacy copy.")
