"""Add an opt-in discovery mode for connection scope."""

from alembic import op
import sqlalchemy as sa


revision = "005_connection_scope"
down_revision = "004_query_reuse"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("connections", sa.Column("include_all_objects", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("connections", "include_all_objects")
