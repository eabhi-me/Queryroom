from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient, MockTransport, Request, Response
from openai import APIStatusError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app import api as connection_api
from app.config import Settings, now
from app.connectors import SqlConnector, fingerprint
from app.main import create_app
from app.models import Base, Connection, Grant, ModelConfiguration, QueryRun
from app.plans import ChangedTarget, QueryPlan
from app.workflows import Proposal
from tests.test_plans import SCHEMA


HEADER = {"X-Workspace-Request": "web"}
PASSWORD = "long-test-password"


class Generator:
    async def ainvoke(self, state):
        question = state["question"].lower()
        payload = {"object": "orders", "fields": ["id", "status"]}
        if "update" in question:
            payload = {"object": "orders", "operation": "update", "values": {"status": "shipped"},
                       "filters": [{"field": "id", "op": "eq", "value": 2}]}
        return {"proposal": Proposal(plan=QueryPlan.model_validate(payload))}


class Store:
    row = None
    writes = 0

    def __init__(self):
        self.row = {"id": 2, "status": "pending", "total": 12}


class Target:
    def __init__(self, store, settings):
        self.store = store
        self.sql = SqlConnector("postgresql", "public", "postgresql://reader:password@db/orders", settings)

    async def catalog(self, allowed):
        return SCHEMA

    def preview(self, plan, catalog):
        return self.sql.preview(plan, catalog)

    async def read(self, plan, catalog):
        return [{"id": 2, "status": self.store.row["status"]}], False

    async def snapshot(self, plan, catalog):
        return fingerprint(self.store.row), dict(self.store.row)

    async def write(self, plan, catalog, expected):
        if fingerprint(self.store.row) != expected:
            raise ChangedTarget("Record changed")
        self.store.row.update(plan.values)
        self.store.writes += 1
        return 1

    async def close(self):
        await self.sql.close()


async def sign_in(client, username):
    response = await client.post("/api/session", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


async def add_connection(admin):
    response = await admin.post("/api/connections", json={
        "name": "Orders", "engine": "postgresql", "namespace": "public",
        "objects": {"orders": ["id", "status", "total"]},
        "read_dsn": "postgresql://reader:reader-pass@db/orders",
        "write_dsn": "postgresql://writer:writer-pass@db/orders",
    })
    assert response.status_code == 201, response.text
    assert "dsn" not in response.text
    return response.json()["id"]


async def test_connection_can_switch_between_selected_and_all_objects(workspace, monkeypatch):
    _, _, admin, _, connection, _ = workspace
    original = (await admin.get("/api/connections")).json()[0]
    assert original["include_all_objects"] is False
    selected = {
        "name": original["name"], "engine": original["engine"], "namespace": original["namespace"],
        "objects": {"orders": ["id"]},
    }
    path = "/api/connections/" + connection
    invalid = await admin.put(path, json={**selected, "include_all_objects": True})
    assert invalid.status_code == 422
    missing = await admin.put(path, json={**selected, "objects": {}})
    assert missing.status_code == 422

    calls = []
    base_open = connection_api.open_connector

    def tracking_connector(*args, **kwargs):
        target = base_open(*args, **kwargs)
        inspect_scope = target.catalog

        async def catalog(scope):
            calls.append(scope)
            return await inspect_scope(scope)

        target.catalog = catalog
        return target

    monkeypatch.setattr("app.api.open_connector", tracking_connector)
    expanded = await admin.put(path, json={**selected, "objects": {}, "include_all_objects": True})
    assert expanded.status_code == 200, expanded.text
    assert expanded.json()["include_all_objects"] is True
    assert expanded.json()["objects"] == {}
    assert (await admin.get(path + "/schema")).status_code == 200
    assert calls == [None]

    saved = await admin.put(path, json=selected)
    assert saved.status_code == 200, saved.text
    assert saved.json()["include_all_objects"] is False
    assert (await admin.get(path + "/schema")).status_code == 200
    assert calls[-1] == {"orders": ["id"]}


async def test_connection_test_works_before_saving_and_sanitizes_driver_errors(workspace, monkeypatch):
    app, store, admin, reviewer, connection, _ = workspace
    path = "/api/connections/test"
    payload = {
        "engine": "postgresql", "namespace": "public", "tls_mode": "local",
        "read_dsn": "postgresql://reader:reader-pass@db/orders",
    }
    assert (await reviewer.post(path, json=payload)).status_code == 403
    captured = []

    def test_connector(engine, namespace, dsn, settings, tls_mode):
        captured.append((engine, namespace, tls_mode))
        return Target(store, settings)

    monkeypatch.setattr("app.api.connector", test_connector)
    ready = await admin.post(path, json=payload)
    assert ready.status_code == 200, ready.text
    assert ready.json() == {"objects": {"orders": ["id", "status", "total"]}}
    assert captured == [("postgresql", "public", "local")]
    prior = await admin.post(path, json={**payload, "read_dsn": None, "connection_id": connection})
    assert prior.status_code == 200

    def rejected(*_args):
        raise ConnectionRefusedError("connection refused at localhost with private value reader-pass")

    monkeypatch.setattr("app.api.connector", rejected)
    failed = await admin.post(path, json=payload)
    assert failed.status_code == 502
    assert "host.docker.internal" in failed.json()["detail"]
    assert "reader-pass" not in failed.text
    assert len((await admin.get("/api/connections")).json()) == 1


async def test_delete_removes_connection_access_and_keeps_audit_history(workspace):
    app, _, admin, reviewer, connection, _ = workspace
    run = await ask(admin, connection, "Read orders")
    path = "/api/connections/" + connection
    assert (await reviewer.delete(path)).status_code == 403
    assert (await admin.delete(path)).status_code == 204
    assert (await admin.get("/api/connections")).json() == []
    assert (await reviewer.get("/api/connections")).json() == []
    assert (await admin.get(path + "/schema")).status_code == 404
    assert (await admin.post(f"/api/queries/{run['id']}/run")).status_code == 404
    assert (await admin.get(f"/api/query-reuse/connections/{connection}/mappings")).status_code == 404
    assert (await admin.delete(path)).status_code == 404
    async with app.state.sessions() as db:
        stored = await db.get(Connection, connection)
        assert stored.read_secret == "" and stored.write_secret is None and stored.deleted_at is not None
        assert not list(await db.scalars(select(Grant).where(Grant.connection_id == connection)))
        assert await db.get(QueryRun, run["id"])
    audit = (await admin.get("/api/audit")).json()
    assert any(event["action"] == "connection.deleted" and event["connection_name"] == "Orders" for event in audit)
    assert await add_connection(admin) != connection


async def grant(admin, connection, user, role, enabled=True):
    response = await admin.put(f"/api/connections/{connection}/grants", json={
        "user_id": user, "role": role, "enabled": enabled,
    })
    assert response.status_code == 200, response.text


@pytest.fixture
async def workspace(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    settings = Settings(
        _env_file=None, database_url=url, redis_url=None, credential_keys=Fernet.generate_key().decode(),
        bootstrap_password=PASSWORD, cookie_secure=False, enable_demo_seed=False, allow_insecure_targets=True,
        openai_api_key=None,
    )
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    store = Store()

    def target(settings, connection, *, write=False):
        return Target(store, settings)

    monkeypatch.setattr("app.api.open_connector", target)
    monkeypatch.setattr("app.runs.open_connector", target)
    app = create_app(settings, generator=Generator())
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with (
            AsyncClient(transport=transport, base_url="http://test", headers=HEADER) as admin,
            AsyncClient(transport=transport, base_url="http://test", headers=HEADER) as reviewer,
        ):
            admin_user = await sign_in(admin, "admin")
            created = await admin.post("/api/users", json={"username": "reviewer", "password": PASSWORD})
            assert created.status_code == 201, created.text
            approver = await sign_in(reviewer, "reviewer")
            connection = await add_connection(admin)
            await grant(admin, connection, admin_user["id"], "requester")
            await grant(admin, connection, admin_user["id"], "approver")
            await grant(admin, connection, approver["id"], "approver")
            yield app, store, admin, reviewer, connection, admin_user["id"]


async def ask(client, connection, question):
    response = await client.post(f"/api/connections/{connection}/queries", json={"question": question})
    assert response.status_code == 200, response.text
    return response.json()


async def request_write(client, connection):
    draft = await ask(client, connection, "Update order 2")
    path = "/api/queries/" + draft["id"]
    assert (await client.post(path + "/run")).status_code == 403
    response = await client.post(path + "/request-approval")
    assert response.status_code == 200, response.text
    assert response.json()["preview"]["before"]["status"] == "pending"
    return path


async def test_reads_role_scope_and_encrypted_credentials(workspace):
    app, _, admin, reviewer, connection, _ = workspace
    no_header = await admin.post("/api/session", headers={"X-Workspace-Request": ""}, json={})
    assert no_header.status_code == 403
    assert (await reviewer.get("/api/users")).status_code == 403
    assert (await reviewer.post(f"/api/connections/{connection}/queries", json={"question": "Read orders"})).status_code == 403
    async with app.state.sessions() as db:
        stored = await db.scalar(select(Connection))
        assert "reader-pass" not in stored.read_secret
        assert app.state.settings.cipher.decrypt(stored.read_secret.encode()).decode().endswith("@db/orders")
    proposal = await ask(admin, connection, "Read orders")
    assert proposal["status"] == "draft"
    rows = await admin.post(f"/api/queries/{proposal['id']}/run")
    assert rows.status_code == 200, rows.text
    assert rows.json()["rows"] == [{"id": 2, "status": "pending"}]
    assert (await reviewer.get(f"/api/queries/{proposal['id']}")).status_code == 404
    assert (await admin.get(f"/api/connections/{connection}/history")).json()[0]["status"] == "succeeded"
    metrics = (await admin.get(f"/api/connections/{connection}/metrics")).json()
    assert (metrics["generated"], metrics["executed"], metrics["rows_returned"]) == (1, 1, 1)
    assert (await admin.delete("/api/session")).status_code == 204
    assert (await admin.get("/api/session")).status_code == 401


async def test_approval_requires_another_user_and_is_consumed_once(workspace):
    _, store, admin, reviewer, connection, _ = workspace
    path = await request_write(admin, connection)
    assert (await admin.get("/api/approvals")).json() == []
    assert (await admin.post(path + "/decision", json={"decision": "approve"})).status_code == 403
    rows = (await reviewer.get("/api/approvals")).json()
    assert len(rows) == 1 and rows[0]["preview"]["before"]["status"] == "pending"
    requester_overview = (await admin.get("/api/approvals/overview")).json()
    assert requester_overview["incoming"] == []
    assert requester_overview["submitted"][0]["status"] == "pending"
    assert (await reviewer.get("/api/approvals/overview")).json()["incoming"][0]["status"] == "pending"
    response = await reviewer.post(path + "/decision", json={"decision": "approve"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "succeeded"
    assert (await admin.get("/api/approvals/overview")).json()["submitted"][0]["status"] == "succeeded"
    reviewer_overview = (await reviewer.get("/api/approvals/overview")).json()
    assert reviewer_overview["incoming"] == []
    assert reviewer_overview["reviewed"][0]["status"] == "succeeded"
    assert (await reviewer.post(path + "/decision", json={"decision": "approve"})).status_code == 409
    assert store.writes == 1 and store.row["status"] == "shipped"
    audit = (await admin.get("/api/audit")).json()
    assert {"approval.requested", "approval.approved", "query.succeeded"} <= {entry["action"] for entry in audit}


@pytest.mark.parametrize("change", ["target", "role", "rejection"])
async def test_changed_and_rejected_requests_do_not_write(workspace, change):
    _, store, admin, reviewer, connection, requester_id = workspace
    path = await request_write(admin, connection)
    if change == "target":
        store.row["status"] = "cancelled"
    if change == "role":
        await grant(admin, connection, requester_id, "requester", False)
    response = await reviewer.post(path + "/decision", json={"decision": "reject" if change == "rejection" else "approve"})
    assert response.status_code == (200 if change == "rejection" else 409), response.text
    detail = await reviewer.get(path)
    assert detail.json()["status"] == ("rejected" if change == "rejection" else "stale")
    requester_overview = (await admin.get("/api/approvals/overview")).json()
    reviewer_overview = (await reviewer.get("/api/approvals/overview")).json()
    assert requester_overview["submitted"][0]["status"] == detail.json()["status"]
    assert reviewer_overview["incoming"] == []
    assert reviewer_overview["reviewed"][0]["status"] == detail.json()["status"]
    if change != "rejection":
        reason = response.json()["detail"]
        assert reason
        assert requester_overview["submitted"][0]["outcome_message"] == reason
        assert reviewer_overview["reviewed"][0]["outcome_message"] == reason
    assert store.writes == 0


async def test_expired_approval_cannot_be_claimed(workspace):
    app, store, admin, reviewer, connection, _ = workspace
    path = await request_write(admin, connection)
    async with app.state.sessions() as db:
        run = await db.get(QueryRun, path.rsplit("/", 1)[-1])
        run.expires_at = now() - timedelta(seconds=1)
        await db.commit()
    assert (await reviewer.get("/api/approvals")).json() == []
    assert (await reviewer.get(path)).json()["status"] == "expired"
    entry = (await admin.get("/api/approvals/overview")).json()["submitted"][0]
    assert entry["status"] == "expired" and entry["outcome_message"]
    assert (await reviewer.post(path + "/decision", json={"decision": "approve"})).status_code == 409
    assert store.writes == 0


async def test_openai_billing_error_reaches_query_workspace_without_raw_provider_message(workspace, monkeypatch):
    app, _, admin, _, connection, _ = workspace

    async def fail(_state):
        raise APIStatusError(
            "raw-provider-details",
            response=Response(429, request=Request("POST", "https://api.openai.com/v1/chat/completions")),
            body={"code": "credit_balance_exhausted"},
        )

    monkeypatch.setattr(app.state.generator, "ainvoke", fail)
    response = await admin.post(f"/api/connections/{connection}/queries", json={"question": "Count orders"})
    assert response.status_code == 503
    assert "credit balance" in response.json()["detail"]
    assert "raw-provider-details" not in response.text


async def test_model_selection_takes_effect_and_tests_use_synthetic_schema(workspace, monkeypatch):
    import json

    app, _, admin, reviewer, connection, _ = workspace
    requests = []
    gemini_key = "test-gemini-credential"
    openai_compatible = {
        "provider": "compatible", "model": "local/test", "base_url": "http://127.0.0.1:1234/v1/",
    }
    gemini = {"provider": "gemini", "model": "gemini-test", "api_key": gemini_key}

    def mock_model(request):
        payload = json.loads(request.content)
        prompt = json.loads(payload["messages"][1]["content"])
        requests.append((str(request.url), request.headers.get("Authorization"), payload["model"], prompt))
        object_name = "inventory" if "inventory" in prompt["schema"] else "orders"
        answer = json.dumps({"plan": {"object": object_name, "fields": ["id"]}})
        return Response(200, json={"choices": [{"message": {"content": "<think>hidden</think>\n" + answer}}]})

    monkeypatch.setattr("app.llm.httpx.AsyncClient", lambda **kwargs: AsyncClient(transport=MockTransport(mock_model), **kwargs))
    for method, route, body in [
        ("GET", "/api/llm-settings", None),
        ("PUT", "/api/llm-settings", gemini),
        ("POST", "/api/llm-settings/test", gemini),
    ]:
        assert (await reviewer.request(method, route, json=body)).status_code == 403

    tested = await admin.post("/api/llm-settings/test", json=gemini)
    assert tested.status_code == 200, tested.text
    assert requests[0][:3] == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "Bearer " + gemini_key, "gemini-test",
    )
    assert set(requests[0][3]["schema"]) == {"inventory"}
    assert (await admin.get("/api/llm-settings")).json()["active_provider"] == "environment"

    saved = await admin.put("/api/llm-settings", json=gemini)
    assert saved.status_code == 200, saved.text
    assert gemini_key not in saved.text
    async with app.state.sessions() as db:
        stored = await db.get(ModelConfiguration, 1)
        key_secret = stored.profiles["gemini"]["key_secret"]
        assert gemini_key not in key_secret
        assert app.state.settings.cipher.decrypt(key_secret.encode()).decode() == gemini_key

    refreshed = await ask(admin, connection, "List all order IDs")
    assert refreshed["status"] == "draft"
    assert requests[-1][2] == "gemini-test"
    assert set(requests[-1][3]["schema"]) == {"orders"}

    assert (await admin.put("/api/llm-settings", json=openai_compatible)).status_code == 200
    await ask(admin, connection, "List order IDs")
    assert requests[-1][:3] == ("http://127.0.0.1:1234/v1/chat/completions", None, "local/test")
    assert (await admin.put("/api/llm-settings", json={"provider": "gemini", "model": "new-gemini"})).status_code == 200
    await ask(admin, connection, "List order IDs")
    assert requests[-1][1:3] == ("Bearer " + gemini_key, "new-gemini")
    assert (await admin.put("/api/llm-settings", json={"provider": "environment"})).status_code == 200
    call_count = len(requests)
    await ask(admin, connection, "Read orders")
    assert len(requests) == call_count


async def test_saved_model_key_is_not_sent_to_new_endpoint(workspace):
    _, _, admin, _, _, _ = workspace
    endpoint = {"provider": "compatible", "model": "local-model", "base_url": "http://localhost:1234/v1"}
    initial = await admin.put("/api/llm-settings", json={**endpoint, "api_key": "test-server-key"})
    assert initial.status_code == 200, initial.text
    new_endpoint = {**endpoint, "base_url": "http://localhost:11434/v1"}
    for method, path in [("PUT", "/api/llm-settings"), ("POST", "/api/llm-settings/test")]:
        response = await admin.request(method, path, json=new_endpoint)
        assert response.status_code == 422, response.text
        assert "new key or clear" in response.json()["detail"]
    cleared = await admin.put("/api/llm-settings", json={**new_endpoint, "clear_key": True})
    assert cleared.status_code == 200, cleared.text
    assert not cleared.json()["profiles"]["compatible"]["has_key"]
