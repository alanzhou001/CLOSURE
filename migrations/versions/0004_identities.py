"""Map each existing execution principal to its own long-lived directory entry."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("""CREATE UNIQUE INDEX one_coordinator ON resources ((data->>'coordinator'))
           WHERE kind='identities' AND (data->>'coordinator')='true'""")
    sql("""CREATE UNIQUE INDEX one_membership ON resources
           ((data->>'identity_id'),(data->>'project_id'))
           WHERE kind='participations' AND data->>'state'='active'""")
    sql("""ALTER TABLE resources ADD CONSTRAINT membership_principal
           CHECK(kind <> 'participations' OR id = (data->>'agent_id'))""")
    sql("""WITH pairs AS MATERIALIZED (
             SELECT a.id AS agent, a.data->>'home_project_id' AS project,
                    a.data->>'name' AS name, gen_random_uuid()::text AS person,
                    coalesce(nullif(btrim(left(s.data->'spec'->>'role',600)),''),'Agent') AS role,
                    a.created_at
             FROM resources a JOIN resources s
               ON s.kind='agent_specs' AND s.id=a.data->>'current_spec_id'
             WHERE a.kind='agents'
           )
           INSERT INTO resources(kind,id,version,data,meta,created_at)
           SELECT 'identities',person,1,
                  jsonb_build_object('name',name,'role',role,'coordinator',false,
                                     'primary_id',null,'backup_id',null),'{}'::jsonb,created_at FROM pairs
           UNION ALL
           SELECT 'participations',agent,1,
                  jsonb_build_object('identity_id',person,'agent_id',agent,'project_id',project,
                                     'state','active','revoked_at',null),'{}'::jsonb,created_at FROM pairs""")
    if sql("""SELECT 1 FROM resources a WHERE a.kind='agents' AND NOT EXISTS
              (SELECT 1 FROM resources p WHERE p.kind='participations' AND p.id=a.id)""").first():
        raise RuntimeError("Missing legacy specification. Repair the isolated copy before upgrade.")
    sql("""UPDATE resources s SET version=s.version+1,
           data=s.data || jsonb_build_object('contact_id',p.data->>'identity_id')
           FROM resources p WHERE p.kind='participations' AND s.kind='spaces'
           AND s.data->>'steward_id'=p.id""")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    if sql("SELECT 1 FROM resources LIMIT 1").first():
        raise RuntimeError("Use a pinned, isolated legacy copy for rollback")
    sql("ALTER TABLE resources DROP CONSTRAINT membership_principal")
    sql("DROP INDEX one_membership")
    sql("DROP INDEX one_coordinator")
