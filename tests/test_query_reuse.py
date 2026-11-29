from app.plans import FieldInfo
from tests.test_api import ask, grant, workspace
from tests.test_plans import SCHEMA


class MemoryRedis:
    def __init__(self):
        self.entries = {}
        self.ttls = {}

    async def eval(self, *_args):
        return 1

    async def get(self, key):
        return self.entries.get(key)

    async def set(self, key, value, *, ex):
        self.entries[key] = value.encode()
        self.ttls[key] = ex


async def test_exact_cache_after_read_and_live_results_for_same_user(workspace):
    app, store, admin, reviewer, connection, _ = workspace
    redis = MemoryRedis()
    app.state.redis = redis
    settings = await admin.put("/api/query-reuse/cache", json={"enabled": True, "ttl_minutes": 30})
    assert settings.json() == {"enabled": True, "ttl_minutes": 30, "available": True}
    assert (await reviewer.get("/api/query-reuse/cache")).status_code == 403

    phrase = "List orders"
    first = await ask(admin, connection, phrase)
    assert first["plan_source"] == "model" and not redis.entries
    assert (await ask(admin, connection, phrase))["plan_source"] == "model"
    run = await admin.post(f"/api/queries/{first['id']}/run")
    assert run.status_code == 200, run.text
    assert list(redis.ttls.values()) == [1800]
    assert "cache_address" not in run.json()["preview"]
    assert all(phrase not in key and b"orders" not in value for key, value in redis.entries.items())

    from_cache = await ask(admin, connection, phrase)
    assert from_cache["plan_source"] == "cache"
    store.row["status"] = "shipped"
    fresh = await admin.post(f"/api/queries/{from_cache['id']}/run")
    assert fresh.json()["rows"][0]["status"] == "shipped"
    assert (await ask(admin, connection, phrase + "?"))["plan_source"] == "model"

    reviewer_id = (await reviewer.get("/api/session")).json()["id"]
    await grant(admin, connection, reviewer_id, "requester")
    assert (await ask(reviewer, connection, phrase))["plan_source"] == "model"
    metrics = await admin.get(f"/api/connections/{connection}/metrics")
    assert metrics.json()["cache_hits"] == 1

    cleared = await admin.put("/api/query-reuse/cache", json={"enabled": True, "ttl_minutes": 30, "clear": True})
    assert cleared.status_code == 200
    assert (await ask(admin, connection, phrase))["plan_source"] == "model"
    assert (await admin.put("/api/query-reuse/cache", json={"enabled": False, "ttl_minutes": 30})).status_code == 200
    assert (await ask(admin, connection, phrase))["plan_source"] == "model"


async def test_schema_change_and_time_relative_questions_do_not_hit_cache(workspace, monkeypatch):
    app, _, admin, _, connection, _ = workspace
    redis = MemoryRedis()
    app.state.redis = redis
    first = await ask(admin, connection, "Show orders from this week")
    assert (await admin.post(f"/api/queries/{first['id']}/run")).status_code == 200
    assert not redis.entries

    same = await ask(admin, connection, "List orders")
    assert (await admin.post(f"/api/queries/{same['id']}/run")).status_code == 200
    assert (await ask(admin, connection, "List orders"))["plan_source"] == "cache"
    changed_schema = {
        "orders": SCHEMA["orders"].model_copy(update={
            "fields": {**SCHEMA["orders"].fields, "customer": FieldInfo(type="TEXT")},
        }),
    }

    async def changed_catalog(*_args, **_kwargs):
        return changed_schema

    monkeypatch.setattr("app.runs.get_catalog", changed_catalog)
    assert (await ask(admin, connection, "List orders"))["plan_source"] == "model"


async def test_saved_queries_bind_parameters_and_bypass_the_model(workspace, monkeypatch):
    app, _, admin, reviewer, connection, _ = workspace
    base = f"/api/query-reuse/connections/{connection}"
    body = {
        "name": "Orders by ID", "aliases": ["Show order {id}", "Find order {id}"],
        "plan": {"object": "orders", "fields": ["id", "status"],
                 "filters": [{"field": "id", "op": "eq", "value": "{id}"}]},
    }
    assert (await reviewer.post(base + "/mappings", json=body)).status_code == 403
    saved = await admin.post(base + "/mappings", json=body)
    assert saved.status_code == 201, saved.text
    identifier = saved.json()["id"]
    assert (await admin.post(base + "/mappings", json=body)).status_code == 409
    write = {"name": "Write", "aliases": ["Write one"], "plan": {"object": "orders", "operation": "delete"}}
    assert (await admin.post(base + "/mappings", json=write)).status_code == 422

    async def unexpected_model(_state):
        raise AssertionError("A saved query must bypass the model")

    monkeypatch.setattr(app.state.generator, "ainvoke", unexpected_model)
    reused = await ask(admin, connection, "FIND ORDER 2")
    assert reused["plan_source"] == "saved"
    assert 2 in reused["preview"]["parameters"].values()
    assert (await admin.post(f"/api/queries/{reused['id']}/run")).status_code == 200
    entries = (await admin.get(base + "/mappings")).json()
    assert entries[0]["hit_count"] == 1
    assert (await admin.get(base + "/suggestions")).json() == []
    assert (await admin.put(base + "/mappings/" + identifier, json={**body, "enabled": False})).status_code == 200
    assert (await admin.delete(base + "/mappings/" + identifier)).status_code == 204
