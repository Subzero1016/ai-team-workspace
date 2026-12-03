"""Index immutable workflow snapshots by tenant, parent and version."""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE INDEX ix_workflow_snapshot_version ON records
        (org, parent, (data->>'version'), created, id) WHERE kind = 'workflow_version'""")


def downgrade():
    op.drop_index("ix_workflow_snapshot_version", table_name="records")
