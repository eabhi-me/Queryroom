"""Persist workspace language model settings."""

from alembic import op
import sqlalchemy as sa


revision = "003_model_configuration"
down_revision = "002_approval_outcome"
branch_labels = None
depends_on = None


def upgrade():
    table = op.create_table(
        "model_configuration",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("active_provider", sa.String(24), nullable=False),
        sa.Column("profiles", sa.JSON(), nullable=False),
    )
    op.bulk_insert(table, [{"id": 1, "active_provider": "environment", "profiles": {}}])


def downgrade():
    op.drop_table("model_configuration")
