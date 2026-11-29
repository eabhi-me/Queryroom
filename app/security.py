import hashlib
import secrets
from datetime import timedelta

from fastapi import Depends, HTTPException, Request, Response
from pwdlib import PasswordHash
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import now
from app.models import AuditEvent, Connection, Grant, LoginSession, User


SESSION_COOKIE = "db_workspace"
PASSWORDS = PasswordHash.recommended()
DUMMY_HASH = PASSWORDS.hash("unused-session-placeholder")


async def db_session(request: Request):
    async with request.app.state.sessions() as session:
        yield session


def audit(db: AsyncSession, action: str, actor=None, connection=None, run=None):
    db.add(AuditEvent(action=action, actor_id=actor, connection_id=connection, query_id=run))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def current_user(request: Request, db: AsyncSession = Depends(db_session)) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        user = await db.scalar(
            select(User).join(LoginSession).where(
                LoginSession.token_hash == token_hash(token), LoginSession.expires_at > now()
            )
        )
        if user:
            return user
    raise HTTPException(401, "Sign in to continue")


async def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Administrator access required")
    return user


async def connection_access(db: AsyncSession, user: User, connection_id: str) -> tuple[Connection, set[str]]:
    connection = await db.get(Connection, connection_id)
    roles = set(await db.scalars(
        select(Grant.role).where(Grant.user_id == user.id, Grant.connection_id == connection_id)
    ))
    if not connection or connection.deleted_at is not None or not (user.is_admin or roles):
        raise HTTPException(404, "Connection not found")
    return connection, roles


async def create_session(request: Request, response: Response, db: AsyncSession, user: User):
    settings = request.app.state.settings
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        await db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(old_token)))
    expires = now() + timedelta(minutes=settings.session_minutes)
    token = secrets.token_urlsafe(32)
    await db.execute(delete(LoginSession).where(LoginSession.expires_at <= now()))
    db.add(LoginSession(token_hash=token_hash(token), user_id=user.id, expires_at=expires))
    audit(db, "session.login", user.id)
    await db.commit()
    response.set_cookie(
        SESSION_COOKIE, token, max_age=settings.session_minutes * 60,
        httponly=True, secure=settings.cookie_secure, samesite="strict", path="/",
    )


async def validate_login(db: AsyncSession, username: str, password: str) -> User:
    user = await db.scalar(select(User).where(User.username == username.lower()))
    valid = await run_in_threadpool(PASSWORDS.verify, password, user.password_hash if user else DUMMY_HASH)
    if not user or not valid:
        audit(db, "session.denied")
        await db.commit()
        raise HTTPException(401, "Invalid username or password")
    return user
