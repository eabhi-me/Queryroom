import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from cryptography.fernet import InvalidToken
from pydantic import BaseModel, Field, SecretStr, model_validator
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import now
from app.connection_errors import connection_error
from app.connectors import connector, matching_targets, target_url
from app.models import AuditEvent, Connection, Grant, LoginSession, SavedQuery, User
from app.plans import Engine, Name, ObjectInfo, PolicyError, Role, TlsMode
from app.security import (
    PASSWORDS, SESSION_COOKIE, admin_user, audit, connection_access, create_session,
    current_user, db_session, token_hash, validate_login,
)


router = APIRouter(prefix="/api")


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr


class NewUser(BaseModel):
    username: str = Field(pattern=r"^[a-z][a-z0-9_.-]{2,63}$")
    password: SecretStr = Field(min_length=12, max_length=200)


class ReadConnectionInput(BaseModel):
    engine: Engine
    namespace: Name
    read_dsn: SecretStr | None = Field(default=None, max_length=2000)
    tls_mode: TlsMode = "auto"


class ConnectionTestInput(ReadConnectionInput):
    connection_id: str | None = Field(default=None, max_length=36)


class ConnectionInput(ReadConnectionInput):
    name: str = Field(min_length=1, max_length=100)
    objects: dict[Name, list[Name]] = Field(default_factory=dict, max_length=30)
    include_all_objects: bool = False
    write_dsn: SecretStr | None = Field(default=None, max_length=2000)
    disable_writes: bool = False

    @model_validator(mode="after")
    def validate_objects(self):
        if self.include_all_objects and self.objects:
            raise ValueError("Choose automatic discovery or enter a list of tables and fields.")
        if not self.include_all_objects and not self.objects:
            raise ValueError("List at least one table or collection, or choose automatic discovery.")
        if any(not fields or len(fields) > 100 for fields in self.objects.values()):
            raise ValueError("Specify 1 to 100 visible fields per table or collection")
        if self.write_dsn and self.disable_writes:
            raise ValueError("Choose whether to enable or disable writes")
        if self.read_dsn and self.write_dsn and self.read_dsn == self.write_dsn:
            raise ValueError("Use separate read and write credentials")
        return self


class GrantInput(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)
    role: Role
    enabled: bool


def user_view(user):
    return {"id": user.id, "username": user.username, "is_admin": user.is_admin}


def session_view(user, settings):
    result = user_view(user)
    if settings.desktop_storage:
        result["desktop_storage"] = settings.desktop_storage
    return result


def can_write_target(settings, connection):
    return not settings.desktop_storage and bool(connection.write_secret)


def connection_view(connection, roles=()):
    return {
        "id": connection.id, "name": connection.name, "engine": connection.engine,
        "namespace": connection.namespace, "objects": connection.objects,
        "include_all_objects": connection.include_all_objects,
        "tls_mode": connection.tls_mode,
        "write_enabled": bool(connection.write_secret), "roles": sorted(roles),
    }


async def rate_limit(request: Request, key: str, allowed: int, seconds: int):
    cache = request.app.state.redis
    if cache is None:
        return
    try:
        count = await cache.eval(
            "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n",
            1, f"dbw:rate:{key}", seconds,
        )
    except RedisError as exc:
        raise HTTPException(503, "Rate limiter is temporarily unavailable") from exc
    if count > allowed:
        raise HTTPException(429, "Request limit reached. Try again shortly.")


async def locked_connection(db, connection_id, *, shared=False):
    return await db.scalar(select(Connection).where(Connection.id == connection_id, Connection.deleted_at.is_(None)).with_for_update(read=shared)
                           .execution_options(populate_existing=True))


def encrypt(settings, value):
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return settings.cipher.encrypt(payload.encode()).decode()


def decrypt(settings, value):
    return json.loads(settings.cipher.decrypt(value.encode()))


def open_connector(settings, connection, *, write=False):
    if write and not can_write_target(settings, connection):
        raise PolicyError("This workspace is read-only")
    secret = connection.write_secret if write else connection.read_secret
    if not secret:
        raise PolicyError("This connection is read-only")
    dsn = settings.cipher.decrypt(secret.encode()).decode()
    return connector(connection.engine, connection.namespace, dsn, settings, connection.tls_mode)


async def get_catalog(request, connection, *, cache_ok=False):
    cache = request.app.state.redis if cache_ok else None
    key = f"dbw:schema:{connection.id}:{connection.revision}"
    if cache is not None:
        try:
            saved = await cache.get(key)
            if saved:
                return {name: ObjectInfo.model_validate(info) for name, info in json.loads(saved).items()}
        except (RedisError, ValueError):
            pass
    db_connector = open_connector(request.app.state.settings, connection)
    try:
        catalog = await db_connector.catalog(None if connection.include_all_objects else connection.objects)
    finally:
        await db_connector.close()
    if cache is not None:
        try:
            await cache.set(key, json.dumps({name: item.model_dump() for name, item in catalog.items()}), ex=45)
        except RedisError:
            pass
    return catalog


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.post("/session")
async def login(data: Login, request: Request, response: Response, db: AsyncSession = Depends(db_session)):
    password = data.password.get_secret_value()
    if len(password) > 200:
        raise HTTPException(401, "Invalid username or password")
    address = request.client.host if request.client else "unknown"
    await rate_limit(request, "login:" + hashlib.sha256(address.encode()).hexdigest(), 12, 60)
    user = await validate_login(db, data.username, password)
    await create_session(request, response, db, user)
    return session_view(user, request.app.state.settings)


@router.get("/session")
async def session(request: Request, user: User = Depends(current_user)):
    return session_view(user, request.app.state.settings)


@router.delete("/session", status_code=204)
async def logout(
    request: Request, response: Response, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    token = request.cookies[SESSION_COOKIE]
    await db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(token)))
    audit(db, "session.logout", user.id)
    await db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/users")
async def users(_user: User = Depends(admin_user), db: AsyncSession = Depends(db_session)):
    return [user_view(user) for user in await db.scalars(select(User).order_by(User.username))]


@router.post("/users", status_code=201)
async def add_user(data: NewUser, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session)):
    hashed = await run_in_threadpool(PASSWORDS.hash, data.password.get_secret_value())
    user = User(username=data.username, password_hash=hashed)
    db.add(user)
    audit(db, "user.created", admin.id)
    try:
        await db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "That username is already registered") from exc
    return user_view(user)


@router.get("/connections")
async def connections(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    grants = (await db.execute(select(Grant.connection_id, Grant.role).where(Grant.user_id == user.id))).all()
    roles = {}
    for connection_id, role in grants:
        roles.setdefault(connection_id, []).append(role)
    statement = select(Connection).where(Connection.deleted_at.is_(None)).order_by(Connection.name)
    if not user.is_admin:
        statement = statement.where(Connection.id.in_(list(roles)))
    return [connection_view(item, roles.get(item.id, ())) for item in await db.scalars(statement)]


def resolve_read_url(data, settings, record):
    if record and (record.engine != data.engine or record.namespace != data.namespace) and not data.read_dsn:
        raise HTTPException(422, "Changing the engine or namespace requires a new read connection URL")
    if data.read_dsn:
        return data.read_dsn.get_secret_value().strip()
    if not record:
        raise HTTPException(422, "Provide a read connection URL")
    try:
        return settings.cipher.decrypt(record.read_secret.encode()).decode()
    except InvalidToken as exc:
        raise HTTPException(422, "The saved credentials could not be decrypted. Enter a new read connection URL.") from exc


async def store_connection(data, request, admin, db, record=None):
    settings = request.app.state.settings
    if settings.desktop_storage and data.write_dsn:
        raise HTTPException(422, "Approval-gated writes require PostgreSQL as the desktop workspace store.")
    read = resolve_read_url(data, settings, record)
    changed_target = record and (record.engine != data.engine or record.namespace != data.namespace)
    write = data.write_dsn.get_secret_value().strip() if data.write_dsn else None
    if not write and record and not changed_target and not data.disable_writes and can_write_target(settings, record):
        try:
            write = settings.cipher.decrypt(record.write_secret.encode()).decode()
        except InvalidToken as exc:
            raise HTTPException(422, "The saved writer credentials could not be decrypted. Enter a new write connection URL.") from exc
    try:
        read_url = target_url(data.engine, data.namespace, read)
        write_url = target_url(data.engine, data.namespace, write) if write else None
        if write_url and not matching_targets(data.engine, read_url, write_url):
            raise PolicyError("Use a different write account on the same database endpoint")
    except PolicyError as exc:
        raise HTTPException(422, str(exc)) from exc
    if record is None:
        record = Connection(revision=0)
        db.add(record)
    record.name = data.name.strip()
    record.engine = data.engine
    record.namespace = data.namespace
    record.objects = data.objects
    record.include_all_objects = data.include_all_objects
    record.tls_mode = data.tls_mode
    record.read_secret = settings.cipher.encrypt(read.encode()).decode()
    record.write_secret = settings.cipher.encrypt(write.encode()).decode() if write else None
    record.revision += 1
    try:
        await db.flush()
        audit(db, "connection.saved", admin.id, record.id)
        await db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "That connection name is already registered") from exc
    return connection_view(record)


@router.post("/connections", status_code=201)
async def add_connection(
    data: ConnectionInput, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    return await store_connection(data, request, admin, db)


@router.post("/connections/test")
async def test_connection(
    data: ConnectionTestInput, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    await rate_limit(request, f"connection-test:{admin.id}", 15, 60)
    record = await db.get(Connection, data.connection_id) if data.connection_id else None
    if data.connection_id and (not record or record.deleted_at is not None):
        raise HTTPException(404, "Connection not found")
    settings = request.app.state.settings
    dsn = resolve_read_url(data, settings, record)
    await db.rollback()
    try:
        target = connector(data.engine, data.namespace, dsn, settings, data.tls_mode)
        try:
            catalog = await target.catalog(None)
        finally:
            await target.close()
    except PolicyError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:
        raise HTTPException(502, connection_error(exc, data.engine)) from None
    return {"objects": {name: list(item.fields) for name, item in catalog.items()}}


@router.put("/connections/{connection_id}")
async def edit_connection(
    connection_id: str, data: ConnectionInput, request: Request,
    admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    connection = await locked_connection(db, connection_id)
    if not connection:
        raise HTTPException(404, "Connection not found")
    return await store_connection(data, request, admin, db, connection)


@router.delete("/connections/{connection_id}", status_code=204)
async def remove_connection(
    connection_id: str, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    connection = await locked_connection(db, connection_id)
    if not connection:
        raise HTTPException(404, "Connection not found")
    connection.deleted_at = now()
    connection.read_secret = ""
    connection.write_secret = None
    connection.objects = {}
    connection.revision += 1
    await db.execute(delete(Grant).where(Grant.connection_id == connection_id))
    await db.execute(delete(SavedQuery).where(SavedQuery.connection_id == connection_id))
    audit(db, "connection.deleted", admin.id, connection_id)
    await db.commit()


@router.get("/connections/{connection_id}/schema")
async def schema(
    connection_id: str, request: Request, refresh: bool = False,
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    connection, _ = await connection_access(db, user, connection_id)
    await rate_limit(request, f"schema:{user.id}", 30, 60)
    try:
        return await get_catalog(request, connection, cache_ok=not refresh)
    except Exception as exc:
        raise HTTPException(502, connection_error(exc, connection.engine)) from None


@router.get("/connections/{connection_id}/grants")
async def grants(connection_id: str, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session)):
    await connection_access(db, admin, connection_id)
    entries = await db.scalars(select(Grant).where(Grant.connection_id == connection_id))
    return [{"user_id": entry.user_id, "role": entry.role} for entry in entries]


@router.put("/connections/{connection_id}/grants")
async def set_grant(
    connection_id: str, data: GrantInput, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    if not await locked_connection(db, connection_id) or not await db.get(User, data.user_id):
        raise HTTPException(404, "User or connection not found")
    identity = (data.user_id, connection_id, data.role)
    existing = await db.get(Grant, identity)
    if data.enabled and existing is None:
        db.add(Grant(user_id=data.user_id, connection_id=connection_id, role=data.role))
        audit(db, "grant.added", admin.id, connection_id)
    elif not data.enabled and existing is not None:
        await db.delete(existing)
        audit(db, "grant.removed", admin.id, connection_id)
    await db.commit()
    return data


@router.get("/audit")
async def events(
    admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    events = await db.execute(select(AuditEvent, Connection.name).outerjoin(Connection)
                              .order_by(AuditEvent.created_at.desc()).limit(50))
    return [{
        "id": event.id, "actor_id": event.actor_id, "connection_id": event.connection_id,
        "connection_name": connection_name,
        "query_id": event.query_id, "action": event.action, "created_at": event.created_at.isoformat() + "Z",
    } for event, connection_name in events]
