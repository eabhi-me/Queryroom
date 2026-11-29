from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, false, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import now


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Connection(Base):
    __tablename__ = "connections"
    __table_args__ = (
        Index("uq_active_connection_name", "name", unique=True,
              postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100))
    engine: Mapped[str] = mapped_column(String(16))
    namespace: Mapped[str] = mapped_column(String(128))
    objects: Mapped[dict] = mapped_column(JSON)
    include_all_objects: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    read_secret: Mapped[str] = mapped_column(Text)
    write_secret: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    tls_mode: Mapped[str] = mapped_column(String(12), default="auto", server_default="auto")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Grant(Base):
    __tablename__ = "connection_grants"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(24), primary_key=True)


class ModelConfiguration(Base):
    __tablename__ = "model_configuration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_provider: Mapped[str] = mapped_column(String(24))
    profiles: Mapped[dict] = mapped_column(JSON)


class QueryCacheSettings(Base):
    __tablename__ = "query_cache_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ttl_minutes: Mapped[int] = mapped_column(Integer, default=1440)
    version: Mapped[int] = mapped_column(Integer, default=1)


class SavedQuery(Base):
    __tablename__ = "saved_queries"
    __table_args__ = (Index("ix_saved_queries_connection_id", "connection_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    definition_secret: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)


class QueryRun(Base):
    __tablename__ = "query_runs"
    __table_args__ = (Index("ix_runs_connection_created", "connection_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    connection_id: Mapped[str] = mapped_column(ForeignKey("connections.id"))
    connection_revision: Mapped[int] = mapped_column(Integer)
    plan_secret: Mapped[str] = mapped_column(Text)
    prompt_secret: Mapped[str] = mapped_column(Text)
    preview_secret: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    generation_ms: Mapped[int] = mapped_column(Integer, default=0)
    execution_ms: Mapped[int | None] = mapped_column(Integer)
    row_count: Mapped[int | None] = mapped_column(Integer)
    snapshot_secret: Mapped[str | None] = mapped_column(Text)
    approver_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    outcome_message: Mapped[str | None] = mapped_column(Text)
    plan_source: Mapped[str] = mapped_column(String(12), default="model", server_default="model")


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    connection_id: Mapped[str | None] = mapped_column(ForeignKey("connections.id"))
    query_id: Mapped[str | None] = mapped_column(ForeignKey("query_runs.id"))
    action: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
