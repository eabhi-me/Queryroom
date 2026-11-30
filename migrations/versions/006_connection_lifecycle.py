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
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table("connections", naming_convention={"uq": "%(table_name)s_%(column_0_name)s_key"}) as batch:
            batch.drop_constraint("connections_name_key", type_="unique")
    else:
        op.drop_constraint("connections_name_key", "connections", type_="unique")
    op.create_index("uq_active_connection_name", "connections", ["name"], unique=True,
                    postgresql_where=sa.text("deleted_at IS NULL"), sqlite_where=sa.text("deleted_at IS NULL"))


def downgrade():
    op.execute(sa.text(
        "UPDATE connections SET name = 'deleted-' || id WHERE deleted_at IS NOT NULL"
    ))
    op.drop_index("uq_active_connection_name", table_name="connections")
    with op.batch_alter_table("connections") as batch:
        batch.create_unique_constraint("connections_name_key", ["name"])
        batch.drop_column("deleted_at")
        batch.drop_column("tls_mode")
