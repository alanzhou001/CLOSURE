"""Unique proposal versions and one application for each intake or project."""

from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    sql = op.get_bind().exec_driver_sql
    sql("LOCK TABLE control,resources,views IN ACCESS EXCLUSIVE MODE")
    if sql("""SELECT 1 FROM resources WHERE
           (kind IN ('runs','turns') AND data->>'state' IN ('queued','running')) OR
           (kind='_attempts' AND data->>'state'='dispatching') OR
           (kind='_m2_calls' AND data->>'state'='reserved') LIMIT 1""").first():
        raise RuntimeError("Drain active runs, turns and dispatches before upgrading to 1.3")
    sql("""CREATE UNIQUE INDEX planning_in_flight ON resources ((data->>'intake_id'))
           WHERE kind='turns' AND data->>'purpose'='planning' AND data->>'state' IN ('queued','running')""")
    sql("""CREATE UNIQUE INDEX proposal_number ON resources
           ((data->>'intake_id'), (data->>'number')) WHERE kind='proposals'""")
    sql("""CREATE UNIQUE INDEX proposal_pending ON resources ((data->>'intake_id'))
           WHERE kind='proposals' AND data->>'state'='pending'""")
    for field in ("intake_id", "proposal_id", "project_id"):
        sql(f"""CREATE UNIQUE INDEX applied_{field} ON resources ((data->>'{field}'))
               WHERE kind='applications'""")
    # Cached snapshots of the prior contract must be reacquired from the new projections.
    sql("DELETE FROM views")


def downgrade():
    sql = op.get_bind().exec_driver_sql
    if sql("""SELECT 1 FROM resources WHERE kind IN
          ('intakes','proposals','applications','model_accounts') LIMIT 1""").first():
        raise RuntimeError("Use a verified pre-planning copy. Preserve all decisions and model receipts.")
    for name in (
        "applied_project_id",
        "applied_proposal_id",
        "applied_intake_id",
        "proposal_pending",
        "proposal_number",
        "planning_in_flight",
    ):
        sql("DROP INDEX " + name)
