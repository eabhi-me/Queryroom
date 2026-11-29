import asyncio
import os

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient

from app.config import Settings
from app.connectors import connector
from app.demo import DEMO_CONNECTIONS
from app.plans import QueryPlan, validate_plan
from benchmarks.run import evaluate
from tests.test_api import HEADER


pytestmark = pytest.mark.skipif(os.environ.get("LIVE_DATABASES") != "1", reason="requires Docker test databases")


def config():
    return Settings(_env_file=None, credential_keys=Fernet.generate_key().decode(), allow_insecure_targets=True)


@pytest.mark.parametrize("entry", DEMO_CONNECTIONS, ids=[entry[1] for entry in DEMO_CONNECTIONS])
async def test_seeded_read_benchmark(entry):
    results = await evaluate(config(), entry)
    assert len(results) == 7
    assert all(case["passed"] for case in results), results


@pytest.mark.parametrize("entry", DEMO_CONNECTIONS, ids=[entry[1] for entry in DEMO_CONNECTIONS])
async def test_guarded_connector_mutations(entry):
    _, engine, namespace, primary, read_url, write_url = entry
    settings = config()
    reader = connector(engine, namespace, read_url, settings)
    writer = connector(engine, namespace, write_url, settings)
    catalog = await reader.catalog({"orders": [primary, "customer", "status", "total"]})
    key = 888
    where = [{"field": primary, "op": "eq", "value": key}]
    remove = QueryPlan.model_validate({"object": "orders", "operation": "delete", "filters": where})
    try:
        create = QueryPlan.model_validate({
            "object": "orders", "operation": "insert",
            "values": {primary: key, "customer": "Integration Test", "total": 12.5, "status": "pending"},
        })
        change = QueryPlan.model_validate({
            "object": "orders", "operation": "update", "values": {"status": "shipped"}, "filters": where,
        })
        for plan in (create, change, remove):
            validate_plan(plan, catalog, engine, True)
        assert (await reader.snapshot(remove, catalog))[0] is None
        assert await writer.write(create, catalog, None) == 1
        expected, before = await reader.snapshot(change, catalog)
        assert before["status"] == "pending"
        assert await writer.write(change, catalog, expected) == 1
        updated, after = await reader.snapshot(remove, catalog)
        assert after["status"] == "shipped"
        assert await writer.write(remove, catalog, updated) == 1
        assert (await reader.snapshot(remove, catalog))[0] is None
    finally:
        remaining, _ = await reader.snapshot(remove, catalog)
        if remaining:
            await writer.write(remove, catalog, remaining)
        await reader.close()
        await writer.close()


async def test_running_api_uses_persistent_approvals_and_atomic_claim():
    base = os.environ["LIVE_API_URL"]
    async with (
        AsyncClient(base_url=base, headers=HEADER, timeout=60) as admin,
        AsyncClient(base_url=base, headers=HEADER, timeout=60) as reviewer,
    ):
        login = await admin.post("/api/session", json={
            "username": os.environ["LIVE_ADMIN_USERNAME"], "password": os.environ["LIVE_ADMIN_PASSWORD"],
        })
        assert login.status_code == 200, login.text
        login = await reviewer.post("/api/session", json={"username": "reviewer", "password": os.environ["LIVE_REVIEWER_PASSWORD"]})
        assert login.status_code == 200, login.text
        items = (await admin.get("/api/connections")).json()
        for item in items:
            assert (await admin.get(f"/api/connections/{item['id']}/schema")).status_code == 200
            checked = await admin.post("/api/connections/test", json={
                "connection_id": item["id"], "engine": item["engine"],
                "namespace": item["namespace"], "tls_mode": item["tls_mode"],
            })
            assert checked.status_code == 200, checked.text
            assert "orders" in checked.json()["objects"]
            draft = await admin.post(f"/api/connections/{item['id']}/queries", json={"question": "How many orders are there?"})
            assert draft.status_code == 200, draft.text
            read = await admin.post(f"/api/queries/{draft.json()['id']}/run")
            assert read.status_code == 200, read.text
            assert read.json()["rows"] == [{"order_count": 5}]
        connection = next(item["id"] for item in items if item["engine"] == "postgresql")
        draft = await admin.post(f"/api/connections/{connection}/queries", json={"question": "Change order 2 status to shipped"})
        assert draft.status_code == 200, draft.text
        path = f"/api/queries/{draft.json()['id']}"
        requested = await admin.post(path + "/request-approval")
        assert requested.status_code == 200, requested.text
        expected_before = requested.json()["preview"]["before"]["status"]
        try:
            results = await asyncio.gather(*[
                reviewer.post(path + "/decision", json={"decision": "approve"}) for _ in range(2)
            ])
            assert sorted(item.status_code for item in results) == [200, 409], [item.text for item in results]
            assert (await admin.get(path)).json()["status"] == "succeeded"
        finally:
            _, engine, namespace, primary, _, write_url = DEMO_CONNECTIONS[0]
            writer = connector(engine, namespace, write_url, config())
            try:
                catalog = await writer.catalog({"orders": [primary, "customer", "status", "total"]})
                reset = QueryPlan.model_validate({
                    "object": "orders", "operation": "update", "values": {"status": expected_before},
                    "filters": [{"field": primary, "op": "eq", "value": 2}],
                })
                expected, _ = await writer.snapshot(reset, catalog)
                await writer.write(reset, catalog, expected)
            finally:
                await writer.close()


async def test_running_api_deletes_connection_and_reuses_name():
    _, engine, namespace, _, read_url, _ = DEMO_CONNECTIONS[0]
    async with AsyncClient(base_url=os.environ["LIVE_API_URL"], headers=HEADER, timeout=60) as admin:
        login = await admin.post("/api/session", json={
            "username": os.environ["LIVE_ADMIN_USERNAME"], "password": os.environ["LIVE_ADMIN_PASSWORD"],
        })
        login.raise_for_status()
        data = {
            "name": "Connection lifecycle test", "engine": engine, "namespace": namespace,
            "tls_mode": "local", "include_all_objects": True, "read_dsn": read_url,
        }
        first = (await admin.post("/api/connections", json=data)).raise_for_status().json()
        assert (await admin.delete(f"/api/connections/{first['id']}")).status_code == 204
        second = (await admin.post("/api/connections", json=data)).raise_for_status().json()
        try:
            listed = (await admin.get("/api/connections")).raise_for_status().json()
            assert [item["id"] for item in listed if item["name"] == data["name"]] == [second["id"]]
        finally:
            (await admin.delete(f"/api/connections/{second['id']}")).raise_for_status()


@pytest.mark.parametrize("engine", ["postgresql", "mysql", "mongodb"])
async def test_running_api_reuses_query_plans_with_redis_and_saved_mappings(engine):
    base = os.environ["LIVE_API_URL"]
    async with AsyncClient(base_url=base, headers=HEADER, timeout=60) as admin:
        login = await admin.post("/api/session", json={
            "username": os.environ["LIVE_ADMIN_USERNAME"], "password": os.environ["LIVE_ADMIN_PASSWORD"],
        })
        login.raise_for_status()
        connections = (await admin.get("/api/connections")).raise_for_status().json()
        connection = next(row["id"] for row in connections if row["engine"] == engine)
        primary_key = "_id" if engine == "mongodb" else "id"
        query_path = f"/api/connections/{connection}/queries"
        cache_path = "/api/query-reuse/cache"
        original = (await admin.get(cache_path)).raise_for_status().json()
        assert original["available"]
        settings = {"enabled": True, "ttl_minutes": original["ttl_minutes"], "clear": True}
        (await admin.put(cache_path, json=settings)).raise_for_status()
        mapping_path = f"/api/query-reuse/connections/{connection}/mappings"
        mapping_id = None
        try:
            question = {"question": "Show the latest orders"}
            first = (await admin.post(query_path, json=question)).raise_for_status().json()
            assert first["plan_source"] == "model"
            first_read = (await admin.post(f"/api/queries/{first['id']}/run")).raise_for_status().json()
            assert len(first_read["rows"]) == 5
            second = (await admin.post(query_path, json=question)).raise_for_status().json()
            assert second["plan_source"] == "cache"
            repeat_read = (await admin.post(f"/api/queries/{second['id']}/run")).raise_for_status().json()
            assert repeat_read["rows"] == first_read["rows"]
            recent = (await admin.get(mapping_path.rsplit("/", 1)[0] + "/suggestions")).raise_for_status().json()
            matching = next(row for row in recent if row["question"] == question["question"])
            assert matching["count"] >= 2 and matching["plan"]["object"] == "orders"

            mapped = (await admin.post(mapping_path, json={
                "name": "Query reuse integration test",
                "aliases": ["List test order {id}"],
                "plan": {"object": "orders", "fields": [primary_key],
                         "filters": [{"field": primary_key, "op": "eq", "value": "{id}"}]},
            })).raise_for_status().json()
            mapping_id = mapped["id"]
            draft = (await admin.post(query_path, json={"question": "List test order 2"})).raise_for_status().json()
            assert draft["plan_source"] == "saved"
            result = (await admin.post(f"/api/queries/{draft['id']}/run")).raise_for_status().json()
            assert result["rows"] == [{primary_key: 2}]
        finally:
            if mapping_id:
                (await admin.delete(f"{mapping_path}/{mapping_id}")).raise_for_status()
            (await admin.put(cache_path, json={
                "enabled": original["enabled"], "ttl_minutes": original["ttl_minutes"], "clear": True,
            })).raise_for_status()


@pytest.mark.parametrize("engine", ["postgresql", "mysql", "mongodb"])
async def test_running_api_validates_and_edits_manual_queries(engine):
    base = os.environ["LIVE_API_URL"]
    async with AsyncClient(base_url=base, headers=HEADER, timeout=60) as admin:
        login = await admin.post("/api/session", json={
            "username": os.environ["LIVE_ADMIN_USERNAME"], "password": os.environ["LIVE_ADMIN_PASSWORD"],
        })
        login.raise_for_status()
        connections = (await admin.get("/api/connections")).raise_for_status().json()
        connection = next(row["id"] for row in connections if row["engine"] == engine)
        primary_key = "_id" if engine == "mongodb" else "id"
        path = f"/api/connections/{connection}/manual-query"
        data = {"format": "plan", "plan": {
            "object": "orders", "fields": [primary_key], "filters": [{"field": primary_key, "op": "eq", "value": 2}],
        }} if engine == "mongodb" else {
            "format": "sql", "statement": "SELECT id FROM orders WHERE id = :id", "parameters": {"id": 2},
        }
        draft = (await admin.post(path, json=data)).raise_for_status().json()
        first = (await admin.post(f"/api/queries/{draft['id']}/run")).raise_for_status().json()
        assert first["rows"] == [{primary_key: 2}]

        plan = (await admin.get(f"/api/queries/{draft['id']}/editor")).raise_for_status().json()["plan"]
        plan["filters"][0]["value"] = 3
        edited = (await admin.post(path, json={
            "format": "plan", "plan": plan, "source_run_id": draft["id"],
        })).raise_for_status().json()
        assert edited["plan_source"] == "edited"
        second = (await admin.post(f"/api/queries/{edited['id']}/run")).raise_for_status().json()
        assert second["rows"] == [{primary_key: 3}]


@pytest.mark.parametrize("entry", DEMO_CONNECTIONS, ids=[entry[1] for entry in DEMO_CONNECTIONS])
async def test_all_object_discovery_respects_read_access(entry):
    _, engine, namespace, primary_key, read_url, write_url = entry
    settings = config()
    reader = connector(engine, namespace, read_url, settings)
    try:
        discovered = await reader.catalog(None)
        assert {"orders"} <= discovered.keys()
        assert {primary_key, "status", "total"} <= discovered["orders"].fields.keys()
        if engine == "mongodb":
            # The fixture account has find on orders and lacks database-wide listCollections.
            scoped = connector(engine, namespace, write_url, settings)
            try:
                assert set(await scoped.catalog(None)) == {"orders"}
            finally:
                await scoped.close()
        if engine == "postgresql":
            administrator = connector(
                engine, namespace, "postgresql://postgres:demo-admin@demo-postgres:5432/workspace_demo", settings,
            )
            try:
                async with administrator.engine.begin() as db:
                    await db.exec_driver_sql("CREATE TABLE public.scope_check_visible (id integer PRIMARY KEY, hidden text)")
                    await db.exec_driver_sql("CREATE TABLE public.scope_check_hidden (id integer)")
                    await db.exec_driver_sql("GRANT SELECT (id) ON public.scope_check_visible TO demo_reader")
                current = await reader.catalog(None)
                assert set(current["scope_check_visible"].fields) == {"id"}
                assert "scope_check_hidden" not in current
                assert set(await reader.catalog({"orders": ["id"]})) == {"orders"}
            finally:
                async with administrator.engine.begin() as db:
                    await db.exec_driver_sql("DROP TABLE IF EXISTS public.scope_check_visible, public.scope_check_hidden")
                await administrator.close()
    finally:
        await reader.close()
