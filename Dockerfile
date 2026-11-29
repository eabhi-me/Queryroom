FROM ghcr.io/astral-sh/uv:0.10.8 AS uv
FROM python:3.12-slim AS dependencies
COPY --from=uv /uv /bin/uv
WORKDIR /srv
ENV UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/srv/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./

FROM dependencies AS test
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --extra test --no-install-project
COPY app app
COPY tests tests
COPY benchmarks benchmarks
CMD ["python", "-m", "pytest", "-q"]

FROM dependencies AS api
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY app app
COPY alembic.ini ./
COPY migrations migrations
RUN useradd --no-create-home --uid 10001 workspace
USER workspace
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
