import asyncio
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.demo import seed_demo
from app.model_settings import router as model_settings_router
from app.models import User
from app.query_reuse import router as query_reuse_router
from app.runs import router
from app.security import PASSWORDS
from app.workflows import make_approval_graph, make_generator


async def bootstrap(sessions, settings):
    async with sessions() as db:
        admin = await db.scalar(select(User).where(User.username == settings.bootstrap_username))
        if not admin and settings.bootstrap_password:
            password = settings.bootstrap_password.get_secret_value()
            if len(password) < 12 or len(password) > 200:
                raise ValueError("Bootstrap password must contain 12 to 200 characters")
            hashed = await run_in_threadpool(PASSWORDS.hash, password)
            admin = User(username=settings.bootstrap_username, password_hash=hashed, is_admin=True)
            db.add(admin)
            await db.flush()
        if settings.enable_demo_seed:
            await seed_demo(db, settings, admin)
        await db.commit()


def create_app(settings: Settings | None = None, *, checkpointer=None, generator=None, optional_redis=False):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings()
        config.cipher
        async with AsyncExitStack() as stack:
            database = create_async_engine(config.database_url, pool_pre_ping=True, hide_parameters=True)
            stack.push_async_callback(database.dispose)
            app.state.sessions = async_sessionmaker(database, expire_on_commit=False)
            app.state.settings = config
            app.state.redis = None
            if config.redis_url:
                try:
                    cache = Redis.from_url(config.redis_url, socket_timeout=2, socket_connect_timeout=2)
                    stack.push_async_callback(cache.aclose)
                    async with asyncio.timeout(3 if optional_redis else None):
                        await cache.ping()
                except (RedisError, ValueError, TimeoutError):
                    if not optional_redis:
                        raise
                else:
                    app.state.redis = cache
            storage = checkpointer
            if storage is None and make_url(config.database_url).get_backend_name() == "postgresql":
                url = make_url(config.database_url)
                conninfo = make_conninfo(
                    host=url.host, port=url.port or 5432, user=url.username, password=url.password, dbname=url.database,
                    **dict(url.query),
                )
                pool = await stack.enter_async_context(AsyncConnectionPool(
                    conninfo, min_size=1, max_size=4, open=False,
                    kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
                ))
                storage = AsyncPostgresSaver(pool)
                await storage.setup()
            app.state.approval = make_approval_graph(storage or InMemorySaver())
            app.state.generator = generator or make_generator(config)
            await bootstrap(app.state.sessions, config)
            yield

    service = FastAPI(title="Database Workspace", version="0.1.2", lifespan=lifespan)
    service.include_router(router)
    service.include_router(model_settings_router)
    service.include_router(query_reuse_router)

    @service.middleware("http")
    async def same_origin_requests(request: Request, call_next):
        if (
            request.url.path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.headers.get("X-Workspace-Request") != "web"
        ):
            return JSONResponse({"detail": "The request header is missing"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @service.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        # Validation inputs may contain passwords or connection URLs.
        return JSONResponse(status_code=422, content={"detail": [
            {"field": ".".join(map(str, entry["loc"])), "message": entry["msg"]}
            for entry in error.errors()
        ]})

    return service


app = create_app()
