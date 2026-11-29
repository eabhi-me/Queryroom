"""Support per-connection TLS and retain audit references for deleted connections."""

from alembic import op
import sqlalchemy as sa


revision = "006_connection_lifecycle"
down_revision = "005_connection_scope"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("connections", sa.Column("tls_mode", sa.String(12), nullable=False, server_default="auto"))
    op.add_column("connections", sa.Column("deleted_at", sa.DateTime(), nullable=True))
    op.drop_constraint("connections_name_key", "connections", type_="unique")
    op.create_index("uq_active_connection_name", "connections", ["name"], unique=True,
                    postgresql_where=sa.text("deleted_at IS NULL"))


def downgrade():
    op.execute(sa.text(
        "UPDATE connections SET name = 'deleted-' || id WHERE deleted_at IS NOT NULL"
    ))
    op.drop_index("uq_active_connection_name", table_name="connections")
    op.create_unique_constraint("connections_name_key", "connections", ["name"])
    op.drop_column("connections", "deleted_at")
    op.drop_column("connections", "tls_mode")
