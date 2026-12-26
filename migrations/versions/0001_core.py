"""PostgreSQL transactional store with typed relational integrity indexes."""

from alembic import op

revision = "0001"
down_revision = None
tables = {
    "control": "id int PRIMARY KEY CHECK(id=1), seq bigint NOT NULL DEFAULT 0, floor bigint NOT NULL DEFAULT 0",
    "resources": """kind text NOT NULL,id text NOT NULL, version bigint NOT NULL CHECK(version>0),
 data jsonb NOT NULL CHECK(jsonb_typeof(data)='object'), meta jsonb NOT NULL, created_at text NOT NULL,
 PRIMARY KEY(kind,id)""",
    "commands": "principal_id text, key text, worker_id text, run_id text, request_hash text NOT NULL, command_id text UNIQUE, response jsonb, cursor bigint, PRIMARY KEY(principal_id,key)",
    "tokens": "token_hash text PRIMARY KEY, role text NOT NULL, actor jsonb NOT NULL, expires_at timestamptz NOT NULL, revoked boolean NOT NULL DEFAULT false",
    "events": "seq bigint PRIMARY KEY, event_id text UNIQUE, payload jsonb NOT NULL",
    "outbox": "event_id text PRIMARY KEY REFERENCES events(event_id), attempts int DEFAULT 0, available_at timestamptz DEFAULT now(), delivered boolean DEFAULT false, failed boolean DEFAULT false, last_error text",
    "consumer_receipts": "consumer text, event_id text REFERENCES events(event_id), PRIMARY KEY(consumer,event_id)",
    "views": "id text PRIMARY KEY, session_id text, query_hash text, epoch bigint, as_of bigint, expires_at timestamptz, resources jsonb",
    "missions": "id text PRIMARY KEY, first_project_id text NOT NULL",
    "projects": "id text PRIMARY KEY, mission_id text NOT NULL REFERENCES missions DEFERRABLE INITIALLY DEFERRED, UNIQUE(id,mission_id)",
    "tasks": "id text PRIMARY KEY, project_id text NOT NULL REFERENCES projects DEFERRABLE INITIALLY DEFERRED, UNIQUE(project_id,id)",
    "graph_nodes": """project_id text, revision bigint, task_id text, PRIMARY KEY(project_id,revision,task_id),
 FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,id) DEFERRABLE INITIALLY DEFERRED""",
    "graph_edges": """project_id text, revision bigint, origin text, dest text,
 PRIMARY KEY(project_id,revision,origin,dest), CHECK(origin<>dest),
 FOREIGN KEY(project_id,revision,origin) REFERENCES graph_nodes DEFERRABLE INITIALLY DEFERRED,
 FOREIGN KEY(project_id,revision,dest) REFERENCES graph_nodes DEFERRABLE INITIALLY DEFERRED""",
    "runs": """id text PRIMARY KEY, task_id text NOT NULL, attempt int NOT NULL CHECK(attempt>0),
 state text NOT NULL CHECK(state IN ('queued','running','failed','yielded','unknown','cancelled','succeeded')),
 recovery_point_id text, UNIQUE(task_id,attempt), FOREIGN KEY(task_id) REFERENCES tasks DEFERRABLE INITIALLY DEFERRED""",
    "knowledge_versions": "id text PRIMARY KEY, item_id text NOT NULL, revision bigint NOT NULL, UNIQUE(item_id,revision)",
    "artifacts": "id text PRIMARY KEY",
    "snapshots": "id text PRIMARY KEY",
    "snapshot_refs": """snapshot_id text NOT NULL REFERENCES snapshots DEFERRABLE INITIALLY DEFERRED,
 knowledge_version_id text REFERENCES knowledge_versions DEFERRABLE INITIALLY DEFERRED,
 artifact_id text REFERENCES artifacts DEFERRABLE INITIALLY DEFERRED,
 CHECK ((knowledge_version_id IS NULL)<>(artifact_id IS NULL))""",
    "reviews": "id text PRIMARY KEY, job_id text NOT NULL, reviewer_id text NOT NULL, status text NOT NULL",
    "effect_attempts": "id text PRIMARY KEY,intent_id text NOT NULL,approval_id text NOT NULL UNIQUE,state text NOT NULL",
    "reservation_details": "reservation_id text,charge_id text,PRIMARY KEY(reservation_id,charge_id)",
}


def upgrade():
    for name, columns in tables.items():
        op.execute(f"CREATE TABLE {name} ({columns})")
    op.execute(
        "ALTER TABLE missions ADD CONSTRAINT first_project_fk FOREIGN KEY(first_project_id,id) REFERENCES projects(id,mission_id) DEFERRABLE INITIALLY DEFERRED"
    )
    for statement in [
        "task_one_active ON runs(task_id) WHERE state IN ('queued','running')",
        "recovery_once ON runs(recovery_point_id) WHERE state IN ('queued','running')",
        "one_pending_review ON reviews(job_id) WHERE status='pending'",
        "snap_knowledge ON snapshot_refs(knowledge_version_id,snapshot_id) WHERE knowledge_version_id IS NOT NULL",
        "snap_artifact ON snapshot_refs(artifact_id,snapshot_id) WHERE artifact_id IS NOT NULL",
        "use_approval_once ON effect_attempts(approval_id)",
        "one_open_send ON effect_attempts(intent_id) WHERE state IN ('dispatching','unknown')",
        "worker_receipt_key ON commands(worker_id,key) WHERE worker_id IS NOT NULL",
        "claim_once ON resources((data->>'run_id')) WHERE kind='_claims'",
        "charge_once ON resources((data->>'run_id'),(data->>'call_key'),(data->>'unit')) WHERE kind='_charges'",
        "entry_once ON resources((data->>'account_id'),(data->>'operation_key')) WHERE kind='_entries'",
        "one_reservation ON resources((data->>'run_id'),(data->>'account_id')) WHERE kind='reservations'",
        "one_budget ON resources((data->>'mode'),(data->'scope'->>'id'),(data->>'unit')) WHERE kind='budgets'",
        "active_approval ON resources((data->>'intent_id')) WHERE kind='approvals' AND data->>'status' IN ('pending','approved')",
        "reapprove_attempt ON resources((meta->>'reapproval_of_attempt_id')) WHERE kind='approvals'",
        "once_delegated ON resources((data->>'parent_run_id')) WHERE kind='delegations'",
        "open_grant ON resources((data->>'principal_id'),(data->'scope'->>'id'),(data->>'capability_id')) WHERE kind='grants' AND data->>'revoked_at' IS NULL",
    ]:
        op.execute("CREATE UNIQUE INDEX " + statement)


def downgrade():
    op.execute("ALTER TABLE missions DROP CONSTRAINT first_project_fk")
    for name in reversed(tables):
        op.execute("DROP TABLE " + name)
