# Queryroom application report

Workspace reviewed on 29 November 2026.

## Overview

Queryroom is a FastAPI and React application for querying PostgreSQL, MySQL, and MongoDB. A user can ask a question, enter a manual query, or edit a generated draft. Queryroom validates the draft against the connection’s schema and field permissions, then shows a preview. Reads run on demand. Supported single-record writes go through a separate approval workflow.

The frontend includes Query workspace, History, Approvals, Performance, Query library, Administration, and About. Administrators manage saved question mappings and the cache in Query library, and connections, users, roles, model providers, and audit events in Administration. The [About page](frontend/src/About.tsx) provides the in-app manual. The [database connection guide](DATABASE_CONNECTION_GUIDE.md) covers Windows, LAN, cloud, and Atlas connections.

## Architecture

~~~mermaid
flowchart LR
    Browser["Browser · React workspace"] --> Web["Nginx with Compose · Vite in native development"]
    Web -->|"Same-origin /api"| API["FastAPI · Uvicorn"]
    API --> Policy["Typed plans · schema and policy checks"]
    API --> Graphs["LangGraph · generation and approval workflows"]
    API --> Platform["Platform PostgreSQL · application records"]
    API --> Redis["Redis · plan cache, schema cache, rate limits"]
    Graphs -->|"Scoped schema and question"| Model["Configured cloud or local model"]
    Graphs -->|"Approval checkpoints"| Platform
    Policy --> Connectors["Async database adapters"]
    Connectors --> SQL["Target PostgreSQL or MySQL"]
    Connectors --> Mongo["Target MongoDB or Atlas"]
~~~

The **platform database** stores Queryroom’s accounts, sessions, connection registrations, grants, model settings, query runs, mappings, audit events, and approval checkpoints. It is PostgreSQL in both supported run configurations in this report. **Target databases** supply the tables and collections users query. Administrators configure them separately with dedicated read credentials and, optionally, separate writer credentials.

The browser calls the API through the same web origin. Nginx serves the built React files and proxies `/api/` in Docker. Vite serves the React app and proxies `/api` to `127.0.0.1:8000` during native development. The API opens target database and model connections.

### Tools and technology

| Layer | Tools | Use |
| --- | --- | --- |
| Frontend | React 19, TypeScript, Vite, npm | Workspace UI, typed API client, development server, and frontend build |
| API | Python 3.12 in Docker and CI, FastAPI, Uvicorn, Pydantic | HTTP routes, input validation, environment configuration, and application lifecycle |
| Platform storage | PostgreSQL, SQLAlchemy async, psycopg 3, Alembic | Application records, transactions, and schema migrations |
| Target adapters | SQLAlchemy with psycopg or asyncmy, async PyMongo, SQLGlot | PostgreSQL and MySQL reflection and execution, MongoDB commands and pipelines, and SQL parsing |
| AI and approvals | LangGraph, LangChain OpenAI integration, HTTPX | Typed plan generation, OpenAI-compatible model requests, and checkpointed human review |
| Cache and limits | Redis | Eligible read-plan reuse, short-lived schema metadata, and API rate limits |
| Account and credential protection | pwdlib with Argon2, hashed session tokens, Fernet and MultiFernet | Password verification, browser sessions, credential encryption, and encryption-key rotation |
| Build and verification | uv, Docker Compose, Nginx, pytest, pytest-asyncio, GitHub Actions | Dependency locking, repeatable runtime, automated tests, and CI |

Full dependency constraints are in [pyproject.toml](pyproject.toml) and [frontend/package.json](frontend/package.json). Versions are locked in `uv.lock` and `frontend/package-lock.json`.

## Repository structure

| Location | Responsibility |
| --- | --- |
| [app/main.py](app/main.py), [app/config.py](app/config.py) | FastAPI entry point, settings, startup dependencies, and administrator bootstrap |
| [app/api.py](app/api.py), [app/security.py](app/security.py), [app/models.py](app/models.py) | Sessions, users, role grants, connections, audit events, and platform data models |
| [app/runs.py](app/runs.py) | Query generation and editing endpoints, execution, approvals, history, and performance metrics |
| [app/plans.py](app/plans.py), [app/manual_sql.py](app/manual_sql.py), [app/connectors.py](app/connectors.py) | Typed query grammar, manual SQL conversion, schema discovery, and target execution |
| [app/workflows.py](app/workflows.py), [app/llm.py](app/llm.py), [app/model_settings.py](app/model_settings.py) | LangGraph workflows, provider integration, model configuration, and model tests |
| [app/query_reuse.py](app/query_reuse.py) | Cached plan lookup, saved question mappings, and parameter binding |
| [frontend/src](frontend/src) | Main layout, typed API client, query editor, results, administration, and About page |
| [migrations](migrations), [fixtures](fixtures), [scripts](scripts) | Platform schema upgrades, demo data, and environment initialization |
| [tests](tests), [benchmarks](benchmarks), [GitHub Actions workflow](.github/workflows/ci.yml) | Unit, API, and live connector tests, evaluation benchmarks, and CI |
| [compose.yaml](compose.yaml), [Dockerfile](Dockerfile), [frontend/Dockerfile](frontend/Dockerfile) | Local services, Python API and test images, and the production frontend image |

## User and execution workflows

### Connect and grant access

1. Sign in as an administrator and open **Administration → Database connection → New connection**.
2. Select an engine, enter the read connection URL, choose a TLS mode, and set the scope. PostgreSQL uses the **Schema** field and takes the database name from the URL. MySQL and MongoDB use **Database**. An Atlas URI with an empty database path uses the database entered in the form.
3. Choose all readable tables or collections, or list selected objects and fields. Click **Test connection** to check the read login and inspect discoverable objects, then click **Save connection**. The API uses the read account for introspection. For MongoDB, field discovery can use collection validators and a bounded sample of documents.
4. Grant roles under **Users and access**. A reader can generate and run reads. A requester can also submit supported writes. An approver can review another user’s write request. Administrators manage the workspace and can read from connections. Requesting and approving writes still requires the corresponding connection role.
5. To remove a registration, select **Delete connection** and confirm. Queryroom clears stored credentials, grants, and saved mappings, and records the deletion in the audit log.

### Generate, edit, and run a read

1. The user selects a connection and either asks a question or opens **Manual query**. The API verifies the session and the user’s connection access, then obtains the scoped schema.
2. For a question, Queryroom checks administrator-defined saved mappings first, then the repeat-question cache, then the configured model. A mapping can bind a typed value from a phrase such as `Show order {id}`. The model receives the question, engine, write capability, and scoped schema metadata. Credentials and query results are kept out of the model request.
3. Manual input uses a SQL statement with optional named parameters on PostgreSQL or MySQL, or a structured JSON query plan. **Edit query** opens an existing draft’s statement or plan. **Validate & preview** creates a new draft from manual input or edits.
4. The API validates the typed plan against the connection scope and supported operations. It renders a statement or MongoDB command for inspection and stores the draft, timings, and plan source.
5. **Run query** rechecks access, connection revision, and the relevant schema. The connector executes with read credentials and time and result bounds. PostgreSQL and MySQL reads use read-only transactions. SQL values are bound as parameters and MongoDB operations are built from the validated plan.
6. The API delivers rows to the browser and records the execution outcome, duration, and row count. History retains that metadata and the encrypted query details. Eligible successful generated reads populate the plan cache. A cache hit reuses the plan and fetches current rows when run.

### Request and approve a write

1. The administrator enables writes using a separate database account on the same endpoint. A user with the requester role generates or enters a supported single-record insert, update, or delete. Updates and deletes use a primary-key equality filter. Commands such as `DROP` and `TRUNCATE`, bulk changes, and schema changes fall outside the supported grammar.
2. **Request approval** checks access and captures the before-state and fingerprint through the read connection. The API creates an expiring pending request, and LangGraph checkpoints the workflow in the platform database.
3. A different user with the approver role inspects the pending request in **Approvals** and approves or rejects it. The platform database atomically claims the pending run to prevent concurrent decisions from executing the same write twice.
4. Before an approved write, the API checks role grants, expiry, connection revision, schema, and record state again. SQL connectors lock and check the target row for transactional writes. MongoDB compares the document state in its guarded write. The requester sees the outcome under **Approvals → My requests**.
5. A changed record, schema, permission, or connection can make a draft stale. A write with an uncertain outcome requires verification against the target database and audit log before submitting a replacement request.

### Models, caching, and observability

- **Model selection** supports OpenAI, Google Gemini, Ollama, and OpenAI-compatible servers. **Test model** uses a synthetic schema and validates a proposed plan before **Save model** switches the active provider. The demo can answer its built-in example questions when enabled and no model is configured.
- **Query cache** stores eligible read plans for the same user, question, connection revision, and schema context. The default expiry is 24 hours and administrators can configure it. Relative-date questions bypass this cache. Saved mappings are stored in PostgreSQL and also work in a native setup with Redis disabled.
- **History** lists the signed-in user’s recent runs on the selected connection. **Performance** reports generation and execution counts, error rate, p95 latency, row counts, and cache and mapping hits. The administrator **Audit log** tracks sign-in, connection, query, and approval events.
- **Secrets and sessions** use encrypted credential URLs and provider API keys, hashed passwords and session tokens, and HTTP-only session cookies. Passwords and model keys belong in environment or administrator settings. Preserve `CREDENTIAL_KEYS` when restoring the platform database so stored secrets remain decryptable.

## Run with Docker Compose

### Services and data

| Service | Role and address |
| --- | --- |
| `web` | Builds React with Node 22 and serves it through Nginx. The default Windows host address is `http://localhost:8080`. |
| `api` | Runs `alembic upgrade head` and starts Uvicorn. Nginx reaches it at `api:8000` on the Compose network. |
| `platform` | PostgreSQL 16 platform database at `platform:5432`. The `platform-data` named volume stores application data. |
| `redis` | Redis 7 at `redis:6379` for caching and API rate limits. |
| `demo-postgres`, `demo-mysql`, `demo-mongo` | PostgreSQL 16, MySQL 8.4, and MongoDB 8.0 seeded with example orders. Each database has its own named volume. |
| `tests` | On-demand test image used for live database tests and benchmarks. |

The web port binds to `127.0.0.1` on Windows. The API, Redis, platform PostgreSQL, and fixture databases use the internal Compose network. For an external database running directly on the same Windows host, use `host.docker.internal` in the registered target URL. For a remote database or model, use an endpoint reachable from the API container.

### Start and check the stack

Open Docker Desktop and wait for the Linux engine. Run these commands from the repository root in PowerShell.

~~~powershell
python scripts/init_env.py
docker compose up --build -d --wait
docker compose ps
Invoke-RestMethod http://localhost:8080/api/health
~~~

Open [Queryroom](http://localhost:8080). For a new platform database, use `BOOTSTRAP_USERNAME` and `BOOTSTRAP_PASSWORD` from `.env`. When demo seeding is enabled, a separate `reviewer` account uses `DEMO_REVIEWER_PASSWORD`. The environment script keeps an existing `.env`.

Use `docker compose stop` to stop the services and keep their data. Start them again with `docker compose up -d --wait`. The named volumes hold both workspace data and fixture data.

### Local status when reviewed

On 29 November 2026, the Docker Desktop Linux engine was unreachable. The Docker endpoint on port `8080` and the native development endpoints on ports `8000` and `5173` did not respond. The workspace `.env` specifies `WEB_PORT=8080`, `ENABLE_DEMO_SEED=true`, `COOKIE_SECURE=false`, and `ALLOW_INSECURE_TARGETS=false`.

## Run directly on Windows without Docker

Use the same FastAPI and React code with a running PostgreSQL server, uv, and Node.js with npm. Python 3.12 and Node.js 22 match the Docker and CI setup. Redis is optional for local development. The separate PostgreSQL, MySQL, and MongoDB demo servers are unnecessary when using your own registered databases.

### Prepare the platform database

In pgAdmin, create a PostgreSQL login named `queryroom` and a database named `queryroom` owned by it. This account and database are for Queryroom’s platform records. When registering a source database, use a dedicated read-only account for that source.

From the repository root, run `uv run --python 3.12 python scripts/init_env.py` if you need to initialize `.env`. Add or update these values in the root `.env`. Use the actual port and a URL-encoded password for the platform login.

~~~dotenv
DATABASE_URL=postgresql+psycopg://queryroom:ENCODED_PASSWORD@127.0.0.1:5432/queryroom
REDIS_URL=
ENABLE_DEMO_SEED=false
COOKIE_SECURE=false
~~~

Keep the generated bootstrap and encryption settings. A blank `REDIS_URL` disables the Redis query-plan and schema caches and Redis-backed rate limits. To use Redis, supply the URL for an accessible Redis instance. `COOKIE_SECURE=false` enables sign-in over local HTTP. Keep `COOKIE_SECURE=true` for an HTTPS deployment.

### Start FastAPI and React

Run these commands in a PowerShell window from the repository root.

~~~powershell
uv sync --locked --python 3.12
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
~~~

Open a second PowerShell window at the repository root and start Vite.

~~~powershell
cd frontend
npm ci
npx vite --host 127.0.0.1 --strictPort
~~~

Open [the React app](http://localhost:5173). Vite sends `/api` requests to FastAPI at `127.0.0.1:8000`. Sign in with the bootstrap credentials for a fresh platform database. Configure a model in **Administration → Query model** for general natural-language questions. **Manual query** works independently of model configuration.

When the API runs directly on Windows, use `127.0.0.1` for databases or model servers on that machine. If you move an existing workspace from Docker, back up and restore the platform PostgreSQL database and keep the original `CREDENTIAL_KEYS`. Update saved URLs that reference Docker-only hostnames. For an Internet-facing deployment, build the React files and serve them behind HTTPS with the API proxied under `/api`. The native commands above are for local development.

## Verification and benchmarks

Run the local Python checks and frontend build from the repository root.

~~~powershell
uv sync --locked --python 3.12 --extra test
uv run --no-sync pytest -q
npm ci --prefix frontend
npm run build --prefix frontend
~~~

Use Docker Desktop for the live PostgreSQL, MySQL, and MongoDB suite and the bundled fixture benchmarks.

~~~powershell
docker compose run --rm --build tests python -m pytest -q tests/test_live.py
docker compose run --rm --build tests python -m benchmarks.run
~~~

The benchmark runs seven seeded cases per engine, checks expected results or policy denials, and reports generation and execution timing. Its default path uses deterministic plans. Pass `--live-model` to the benchmark to evaluate with a configured environment model key. [GitHub Actions](.github/workflows/ci.yml) runs the Python checks, builds React, and runs the live connector suite on pushes and pull requests.

For a functional check after either setup, add a database, click **Test connection**, and run a small read using **Manual query**. This verifies connectivity, schema discovery, preview, and execution independently of model generation.
