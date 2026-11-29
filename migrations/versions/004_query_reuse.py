"""Add saved query mappings and exact-match plan caching."""

from alembic import op
import sqlalchemy as sa


revision = "004_query_reuse"
down_revision = "003_model_configuration"
branch_labels = None
depends_on = None


def upgrade():
    settings = op.create_table(
        "query_cache_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("ttl_minutes", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.bulk_insert(settings, [{"id": 1, "enabled": True, "ttl_minutes": 1440, "version": 1}])
    op.create_table(
        "saved_queries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("definition_secret", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False),
    )
    op.create_index("ix_saved_queries_connection_id", "saved_queries", ["connection_id"])
    op.add_column("query_runs", sa.Column("plan_source", sa.String(12), server_default="model", nullable=False))


def downgrade():
    op.drop_column("query_runs", "plan_source")
    op.drop_table("saved_queries")
    op.drop_table("query_cache_settings")
