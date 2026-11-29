import pytest

from app.manual_sql import plan_from_sql
from app.plans import FieldInfo, ObjectInfo, PolicyError, validate_plan
from tests.test_api import ask, workspace
from tests.test_plans import SCHEMA


@pytest.mark.parametrize("engine,namespace", [("postgresql", "public"), ("mysql", "workspace_demo")])
def test_sql_editor_preserves_filters_groups_and_limits(engine, namespace):
    statement = (
        f"SELECT {namespace}.orders.status AS status, SUM({namespace}.orders.total) AS sales "
        f"FROM {namespace}.orders WHERE id IN (:first, :second) AND total >= 10.05 "
        f"GROUP BY {namespace}.orders.status ORDER BY sales DESC LIMIT :rows"
    )
    plan = plan_from_sql(statement, engine, namespace, SCHEMA, {"first": 1, "second": 2, "rows": 25})
    validate_plan(plan, SCHEMA, engine, False)
    assert plan.group_by == ["status"] and plan.aggregates[0].alias == "sales"
    assert plan.filters[0].value == [1, 2] and plan.filters[1].value == "10.05"
    assert plan.order_by[0].field == "sales" and plan.order_by[0].direction == "desc"
    assert plan.limit == 25
    count = plan_from_sql("SELECT COUNT(*) AS total_orders FROM orders", engine, namespace, SCHEMA, {})
    assert count.aggregates[0].model_dump() == {"function": "count", "field": None, "alias": "total_orders"}


def test_sql_editor_resolves_a_visible_join():
    orders = SCHEMA["orders"].model_copy(update={
        "fields": {**SCHEMA["orders"].fields, "customer_id": FieldInfo(type="INTEGER")},
        "relations": [{"object": "customers", "source": "customer_id", "target": "id"}],
    })
    catalog = {"orders": orders, "customers": ObjectInfo(fields={"id": FieldInfo(type="INTEGER"), "name": FieldInfo(type="TEXT")})}
    plan = plan_from_sql(
        'SELECT o.id AS orders__id, c.name FROM orders o JOIN customers c ON o.customer_id = c.id ORDER BY o.id',
        "postgresql", "public", catalog, {},
    )
    validate_plan(plan, catalog, "postgresql", False)
    assert plan.fields == ["orders.id", "customers.name"] and plan.order_by[0].field == "id"


@pytest.mark.parametrize("statement,operation,parameters", [
    ("INSERT INTO public.orders (id, status) VALUES (:id, :status) RETURNING orders.id",
     "insert", {"id": 5, "status": "pending"}),
    ("UPDATE public.orders SET status = :status WHERE public.orders.id = :match_id RETURNING orders.id",
     "update", {"status": "shipped", "match_id": 2}),
    ("DELETE FROM public.orders WHERE public.orders.id = 2 RETURNING orders.id", "delete", {}),
])
def test_sql_editor_accepts_generated_single_row_write_syntax(statement, operation, parameters):
    plan = plan_from_sql(statement, "postgresql", "public", SCHEMA, parameters)
    validate_plan(plan, SCHEMA, "postgresql", True)
    assert plan.operation == operation


@pytest.mark.parametrize("statement", [
    "DROP TABLE orders", "SELECT * FROM orders; SELECT * FROM orders", "SELECT * FROM unrelated.orders",
    "SELECT id FROM orders WHERE id IN (SELECT id FROM orders)",
    "SELECT id FROM orders WHERE id = 1 OR id = 2", "SELECT id FROM orders FOR UPDATE",
    "SELECT id FROM orders ORDER BY id DESC NULLS LAST", "SELECT id FROM orders WHERE id = :missing",
    "SELECT DISTINCT status FROM orders", "INSERT INTO orders (id, status) VALUES (1, 'A'), (2, 'B')",
])
def test_sql_editor_rejects_unsupported_or_out_of_scope_input(statement):
    with pytest.raises(PolicyError):
        plan_from_sql(statement, "postgresql", "public", SCHEMA, {})


async def test_manual_and_edited_reads_make_independent_drafts(workspace, monkeypatch):
    app, _, admin, reviewer, connection, _ = workspace
    generated = await ask(admin, connection, "List orders")
    editor_path = f"/api/queries/{generated['id']}/editor"
    original = (await admin.get(editor_path)).raise_for_status().json()["plan"]
    assert (await reviewer.get(editor_path)).status_code == 404

    async def unexpected_model(_state):
        raise AssertionError("Manual drafts should bypass the model")

    monkeypatch.setattr(app.state.generator, "ainvoke", unexpected_model)
    path = f"/api/connections/{connection}/manual-query"
    entered = await admin.post(path, json={"format": "sql", "statement": "SELECT id FROM orders WHERE id = :id", "parameters": {"id": 2}})
    assert entered.status_code == 201, entered.text
    assert entered.json()["plan_source"] == "manual"
    assert 2 in entered.json()["preview"]["parameters"].values()

    sql = generated["preview"]["statement"]
    params = {**generated["preview"]["parameters"], "param_1": 5}
    edited = await admin.post(path, json={
        "format": "sql", "statement": sql, "parameters": params, "source_run_id": generated["id"],
    })
    assert edited.status_code == 201, edited.text
    latest = edited.json()
    assert latest["id"] != generated["id"] and latest["status"] == "draft" and latest["plan_source"] == "edited"
    assert 5 in latest["preview"]["parameters"].values()
    assert (await admin.get(editor_path)).raise_for_status().json()["plan"] == original
    assert (await admin.post(f"/api/queries/{latest['id']}/run")).status_code == 200


async def test_manual_write_goes_through_approval_and_edits_create_a_new_draft(workspace):
    _, store, admin, reviewer, connection, _ = workspace
    path = f"/api/connections/{connection}/manual-query"
    rejected = await admin.post(path, json={"format": "sql", "statement": "DELETE FROM orders"})
    assert rejected.status_code == 422
    input_data = {"format": "sql", "statement": "UPDATE orders SET status = :status WHERE id = 2", "parameters": {"status": "shipped"}}
    created = await admin.post(path, json=input_data)
    assert created.status_code == 201, created.text
    original = "/api/queries/" + created.json()["id"]
    assert (await admin.post(original + "/run")).status_code == 403
    assert (await admin.post(original + "/request-approval")).status_code == 200
    edited = await admin.post(path, json={**input_data, "parameters": {"status": "cancelled"}, "source_run_id": created.json()["id"]})
    assert edited.status_code == 201, edited.text
    assert edited.json()["status"] == "draft"
    assert (await admin.get(original)).json()["status"] == "pending"
    assert store.writes == 0
    approved = await reviewer.post(original + "/decision", json={"decision": "approve"})
    assert approved.status_code == 200, approved.text
    assert store.row["status"] == "shipped" and store.writes == 1
