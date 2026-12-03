"""Mark historical runs and fence their leases without deleting user data."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""UPDATE runs SET data = (data::jsonb || jsonb_build_object('engine','legacy',
        'pre_cutover_status',status,'pre_cutover_engine',data->'engine'))::json,
        status = CASE WHEN status IN ('success','failed','cancelled') THEN status ELSE 'paused' END,
        claim = '', lease_until = NULL WHERE COALESCE(data->>'engine','') NOT IN ('legacy','crewai.agent_executor/1','crewai.workflow/1')""")


def downgrade():
    # Old binaries cannot consume native checkpoints. Downgrade only a quiescent,
    # pre-release database, or restore the version-matched backup.
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM runs WHERE data->>'engine' LIKE 'crewai.%')
        THEN RAISE EXCEPTION 'Native histories present: restore a version-matched backup';
        END IF; END $$""")
    op.execute("""UPDATE runs SET status = CASE WHEN status = 'paused'
        THEN CASE WHEN data->>'pre_cutover_status' = 'running' THEN 'queued'
                  ELSE data->>'pre_cutover_status' END ELSE status END,
        data = ((data::jsonb - 'engine' - 'pre_cutover_status' - 'pre_cutover_engine') ||
            CASE WHEN data->>'pre_cutover_engine' IS NOT NULL THEN jsonb_build_object('engine',data->'pre_cutover_engine')
            ELSE '{}'::jsonb END)::json
        WHERE data->>'engine' = 'legacy'""")
