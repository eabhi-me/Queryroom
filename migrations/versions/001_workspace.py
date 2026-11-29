"""Initial workspace schema."""

from alembic import op
import sqlalchemy as sa


revision = "001_workspace"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "users", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "connections", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("engine", sa.String(16), nullable=False), sa.Column("namespace", sa.String(128), nullable=False),
        sa.Column("objects", sa.JSON(), nullable=False), sa.Column("read_secret", sa.Text(), nullable=False),
        sa.Column("write_secret", sa.Text()), sa.Column("revision", sa.Integer(), nullable=False),
    )
    op.create_table(
        "login_sessions", sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_login_sessions_expires_at", "login_sessions", ["expires_at"])
    op.create_table(
        "connection_grants",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("connections.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(24), primary_key=True),
    )
    op.create_table(
        "query_runs", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("connections.id"), nullable=False),
        sa.Column("connection_revision", sa.Integer(), nullable=False),
        sa.Column("plan_secret", sa.Text(), nullable=False), sa.Column("prompt_secret", sa.Text(), nullable=False),
        sa.Column("preview_secret", sa.Text(), nullable=False),
        sa.Column("operation", sa.String(12), nullable=False), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("generation_ms", sa.Integer(), nullable=False), sa.Column("execution_ms", sa.Integer()),
        sa.Column("row_count", sa.Integer()), sa.Column("snapshot_secret", sa.Text()),
        sa.Column("approver_id", sa.String(36), sa.ForeignKey("users.id")), sa.Column("expires_at", sa.DateTime()),
    )
    op.create_index("ix_runs_connection_created", "query_runs", ["connection_id", "created_at"])
    op.create_table(
        "audit_events", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("connections.id")),
        sa.Column("query_id", sa.String(36), sa.ForeignKey("query_runs.id")),
        sa.Column("action", sa.String(40), nullable=False), sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])


def downgrade():
    for table in ("audit_events", "query_runs", "connection_grants", "login_sessions", "connections", "users"):
        op.drop_table(table)
