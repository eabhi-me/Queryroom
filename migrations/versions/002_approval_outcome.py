"""Store execution outcome messages for approval requests."""

from alembic import op
import sqlalchemy as sa


revision = "002_approval_outcome"
down_revision = "001_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("query_runs", sa.Column("outcome_message", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("query_runs", "outcome_message")
