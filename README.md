# Queryroom

Queryroom turns natural-language questions into previewable PostgreSQL, MySQL, and MongoDB queries. It separates query generation from execution and offers approval-gated single-record changes.

Open **About** in the workspace for the feature overview, user manual, connection guide, and setup rules.

For the Windows x64 executable bundle, see the [desktop setup and build guide](WINDOWS_DESKTOP.md).

## Run the local demo

With Python 3.12+ and Docker Compose installed, run from the repository root.

~~~sh
python scripts/init_env.py
docker compose up --build -d --wait
~~~

On Windows, use `py` if it is your Python launcher. Open `http://localhost:8080`, sign in as `admin`, and use the `BOOTSTRAP_PASSWORD` generated in `.env`. The demo databases contain the same five orders. Sign in as `reviewer` in a separate browser profile with `DEMO_REVIEWER_PASSWORD` to approve or reject a requested change.

1. Select a database and choose **How many orders are there?**
2. Click **Generate query**, review the SQL or MongoDB preview, and click **Run query**. The result is five orders.
3. To try approval, generate **Change order 2 status to shipped**, then select **Request approval**. In the reviewer session, open **Approvals** and inspect the record before deciding. The requester can track the result under **Approvals → My requests**.
4. Open **History** and **Performance** to review the runs. The administrator can see the **Audit log** under **Administration**.

The demo works with the built-in questions without a model key. For general natural-language generation, open **Administration → Query model** and choose a provider.

| Provider | Configuration |
| --- | --- |
| OpenAI | Enter the model ID and a key, or leave the key blank to use `OPENAI_API_KEY` from the environment. |
| Google Gemini | Enter the Gemini model ID and a Gemini API key. |
| Ollama | On Docker Desktop, use `http://host.docker.internal:11434/v1` and enter an installed model name exactly as shown by `ollama list`. |
| OpenAI-compatible | Enter the API base URL and model ID for LM Studio, vLLM, OpenRouter, or another server exposing OpenAI Chat Completions. For LM Studio on Docker Desktop, start its server and try `http://host.docker.internal:1234/v1`. |

For a server on the same host as a directly run API, use `127.0.0.1`. In Docker, the URL must be reachable from the API container. A model in the same Compose network can use its service name. The model must be able to return a JSON query plan from a chat request.

**Test model** sends a synthetic schema and validates the proposed plan without running a database query or changing the active model. **Save model** applies the selection to new queries immediately. API keys saved through the admin UI are encrypted. **Environment defaults** restores the `OPENAI_API_KEY` and `LLM_MODEL` behavior, or the demo examples when no environment key is present and demo mode is enabled.

The selected provider receives the question, database engine, and scoped schema metadata. Database rows and credentials stay within the platform. Avoid including secrets in prompts and use trusted model endpoints.

## Enter or edit a query

In the **Query workspace**, select **Manual query** to enter PostgreSQL or MySQL SQL, or a JSON query plan for any connection. For example, `SELECT id, status FROM orders WHERE id = :id` uses `{"id": 2}` under **Named SQL parameters**. A MongoDB example plan is `{"object":"orders","fields":["_id","status"],"filters":[{"field":"_id","op":"eq","value":2}]}`.

Use **Edit query** on a preview to open its statement and parameters, or its JSON plan. **Validate & preview** creates a new draft. A write still requires separate approval for that draft. SQL is translated into the supported query plan, with a single statement, scoped fields, and supported filters, joins, aggregates, sorting, or single-record changes.

## Reuse query plans

Queryroom checks saved mappings and then the repeat-question cache before asking the configured model. Both reuse paths go through the same permissions, validation, and preview as generated queries.

- **Query library → Query cache** controls exact-match reuse. Redis is enabled by default in Compose and plans expire after 24 hours by default. The first eligible successful generated read makes its plan reusable for the same user, question, connection, and current schema. Each execution fetches fresh rows. Relative-date questions are skipped. **Reset cache** invalidates existing entries, which expire automatically in Redis.
- **Query library → Saved queries** lets an admin add a read-only mapping for the currently selected connection. Choose a counting, listing, or filtering starter for an object from the connection’s schema, use a recent successful read, or enter a plan manually. Enter one matching phrase per line. A phrase such as `Show order {id}` works with the filter `{"field":"id","op":"eq","value":"{id}"}` in the JSON plan. Queryroom parses the value using the field type and binds it as a query parameter. Saved mappings are stored in PostgreSQL and work with Redis disabled.
- **Performance** shows cache hits and saved query matches. Query previews also identify the reuse source.

## Connections and access

For a database on another machine or a managed service, follow the [remote database connection guide](DATABASE_CONNECTION_GUIDE.md).

In **Administration**, register a source by specifying the engine and namespace. PostgreSQL uses a schema and the other engines use the database name. Under **Object access**, choose all accessible tables or collections, or list selected objects and fields such as `orders: id, customer, status, total`. Enter an authenticated URL with a dedicated read account. For writes, enable the option and use a separate account on the same database endpoint with only the required write permissions. Grant users roles for that connection.

| Role | Permissions |
| --- | --- |
| Reader | Inspect the scoped schema, generate queries, and run reads |
| Write requester | Read and submit supported single-record changes |
| Approver | Review and decide another user's pending write request |
| Administrator | Manage connections, users, roles, and audit events, and run reads. Writes and reviews still require the respective connection roles. |

The initial query grammar supports field projection, filters, sorting, aggregates, and grouping on all engines. SQL supports one-hop joins on introspected single-column foreign keys. MongoDB uses top-level fields and bounded type inference when a collection validator lacks the needed field types. Writes require an explicit single primary key. Updates and deletes require one primary-key equality filter. Operations like `DROP`, `TRUNCATE`, schema changes, and collection drops are outside the grammar.

## Execution and storage

FastAPI validates a typed plan against the connection scope. SQLAlchemy builds parameterized SQL and SQLGlot parses the rendered statement in the target dialect. The MongoDB connector builds pipelines from allowlisted operations. Reads use dedicated credentials and bounded time and result limits. PostgreSQL and MySQL also use read-only transactions. Redis supplies API rate limits and a short-lived cache for the schema browser.

Write previews capture the exact operation and parameters along with the scoped record as it appeared before approval. An independent approver must act before expiry. PostgreSQL tracks role assignments and claims each pending request once. LangGraph checkpoints the review workflow in PostgreSQL. The executor rechecks permissions, connection settings, schema, and the target record. SQL writers use row locks on transactional targets and MongoDB writers compare the document as part of the atomic update or delete. A write whose outcome is uncertain is never automatically replayed. After an interrupted write, reconcile the query ID against the audit log and target database before submitting a new request.

The platform database holds Argon2id password hashes, hashed session tokens, encrypted credential URLs, encrypted query history and approval previews, and audit metadata. Read results are returned to the user without persisting the rows to history. The app's audit API records workflow and administration events and provides read access for administrators.

The bundled Compose configuration binds the UI to loopback and uses local demo database credentials. For deployment on a network, use HTTPS, leave `COOKIE_SECURE=true` and `ALLOW_INSECURE_TARGETS=false`, disable demo seeding, and provision restricted database accounts and network access. Keep the comma-separated `CREDENTIAL_KEYS` in a secret store. The first key encrypts new records and older keys permit decryption of existing data.

## Verification

~~~sh
uv sync --locked --extra test
uv run --no-sync pytest -q
npm ci --prefix frontend
npm run build --prefix frontend
docker compose run --rm --build tests python -m pytest -q tests/test_live.py
docker compose run --rm tests python -m benchmarks.run
~~~

The deterministic benchmark compares actual rows and policy decisions against seven seeded cases per engine. It includes grouping, filters, empty results, a disallowed field, and a write submitted to a read-only workflow. It reports pass counts and generation and execution timing. Use `--live-model` with an API key for model evaluation. GitHub Actions runs unit and API tests, builds React, and exercises the connectors against all three Docker databases.
