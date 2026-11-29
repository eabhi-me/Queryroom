from cryptography.fernet import InvalidToken
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.models import Connection, Grant, User
from app.security import PASSWORDS


DEMO_CONNECTIONS = [
    (
        "PostgreSQL · Orders", "postgresql", "public", "id",
        "postgresql://demo_reader:demo-read@demo-postgres:5432/workspace_demo",
        "postgresql://demo_writer:demo-write@demo-postgres:5432/workspace_demo",
    ),
    (
        "MySQL · Orders", "mysql", "workspace_demo", "id",
        "mysql://demo_reader:demo-read@demo-mysql:3306/workspace_demo",
        "mysql://demo_writer:demo-write@demo-mysql:3306/workspace_demo",
    ),
    (
        "MongoDB · Orders", "mongodb", "workspace_demo", "_id",
        "mongodb://demo_reader:demo-read@demo-mongo:27017/workspace_demo",
        "mongodb://demo_writer:demo-write@demo-mongo:27017/workspace_demo",
    ),
]


async def seed_demo(db, settings, admin):
    if not settings.demo_reviewer_password or not admin:
        raise RuntimeError("The demo requires separate bootstrap and reviewer credentials")
    reviewer = await db.scalar(select(User).where(User.username == "reviewer"))
    if not reviewer:
        hashed = await run_in_threadpool(PASSWORDS.hash, settings.demo_reviewer_password.get_secret_value())
        reviewer = User(username="reviewer", password_hash=hashed)
        db.add(reviewer)
        await db.flush()
    for name, engine, namespace, primary, read, write in DEMO_CONNECTIONS:
        existing = await db.scalar(select(Connection).where(Connection.name == name).order_by(Connection.deleted_at.is_not(None)))
        if existing:
            if existing.deleted_at is None and existing.tls_mode == "auto" and existing.revision == 1:
                try:
                    original = settings.cipher.decrypt(existing.read_secret.encode()).decode()
                except InvalidToken:
                    continue
                if original == read:
                    existing.tls_mode = "local"
                    existing.revision += 1
            continue
        connection = Connection(
            name=name, engine=engine, namespace=namespace, tls_mode="local",
            objects={"orders": [primary, "customer", "status", "total"]},
            read_secret=settings.cipher.encrypt(read.encode()).decode(),
            write_secret=settings.cipher.encrypt(write.encode()).decode(),
        )
        db.add(connection)
        await db.flush()
        db.add_all([
            Grant(user_id=admin.id, connection_id=connection.id, role="requester"),
            Grant(user_id=reviewer.id, connection_id=connection.id, role="approver"),
        ])
