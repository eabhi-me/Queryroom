from decimal import Decimal

import pytest
from bson.decimal128 import Decimal128
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.config import Settings
from app.connectors import MongoConnector, SqlConnector, fingerprint, matching_targets, scalar, target_url
from app.plans import FieldInfo, ObjectInfo, PolicyError, QueryPlan, validate_plan


SCHEMA = {
    "orders": ObjectInfo(
        fields={"id": FieldInfo(type="INTEGER"), "status": FieldInfo(type="TEXT"), "total": FieldInfo(type="DECIMAL")},
        primary_key=["id"],
    ),
}


@pytest.mark.parametrize("data", [
    {"object": "orders", "operation": "drop"},
    {"object": "orders; SELECT 1"},
    {"object": "orders", "filters": [{"field": "status", "op": "eq", "value": {"$ne": "shipped"}}]},
    {"object": "orders", "filters": [{"field": "status", "op": "in", "value": []}]},
])
def test_unstructured_operation_forms_are_rejected(data):
    with pytest.raises(ValidationError):
        QueryPlan.model_validate(data)


@pytest.mark.parametrize("data", [
    {"object": "orders", "fields": ["password"]},
    {"object": "orders", "operation": "delete"},
    {"object": "orders", "operation": "update", "values": {"id": 8}, "filters": [{"field": "id", "op": "eq", "value": 1}]},
])
def test_scope_and_bounded_writes(data):
    with pytest.raises(PolicyError):
        validate_plan(QueryPlan.model_validate(data), SCHEMA, "postgresql", True)


@pytest.mark.parametrize("engine,namespace,url", [
    ("postgresql", "public", "postgresql://reader:password@db/orders"),
    ("mysql", "sales", "mysql://reader:password@db/sales"),
])
async def test_sql_preview_binds_values(engine, namespace, url):
    settings = Settings(credential_keys=Fernet.generate_key().decode(), allow_insecure_targets=True)
    target = SqlConnector(engine, namespace, url, settings)
    value = "A value with 'quotes' and ; punctuation"
    plan = QueryPlan.model_validate({
        "object": "orders", "fields": ["id"],
        "filters": [{"field": "status", "op": "in", "value": [value]}],
    })
    try:
        validate_plan(plan, SCHEMA, engine, False)
        preview = target.preview(plan, SCHEMA)
        assert value not in preview["statement"]
        assert value in preview["parameters"].values()
        for action in ("insert", "update", "delete"):
            payload = {"object": "orders", "operation": action}
            if action == "insert":
                payload["values"] = {"id": 23, "status": value}
            else:
                payload["filters"] = [{"field": "id", "op": "eq", "value": 23}]
            if action == "update":
                payload["values"] = {"status": value}
            write = QueryPlan.model_validate(payload)
            validate_plan(write, SCHEMA, engine, True)
            with pytest.raises(PolicyError, match="read-only"):
                validate_plan(write, SCHEMA, engine, False)
            write_preview = target.preview(write, SCHEMA)
            assert write_preview["statement"].lower().startswith(action)
            assert value not in write_preview["statement"]
    finally:
        await target.close()


def test_separate_accounts_are_bound_to_the_same_endpoint():
    read = target_url("postgresql", "public", "postgresql://reader:password@db/orders")
    good = target_url("postgresql", "public", "postgresql://writer:password@db:5432/orders")
    bad = target_url("postgresql", "public", "postgresql://writer:password@other/orders")
    same_user = target_url("postgresql", "public", "postgresql://reader:another_password@db/orders")
    assert matching_targets("postgresql", read, good)
    assert not matching_targets("postgresql", read, bad)
    assert not matching_targets("postgresql", read, same_user)


def test_fingerprints_compare_full_values_and_types():
    assert scalar(5.25, FieldInfo(type="Decimal128")) == Decimal128("5.25")
    assert fingerprint({"a": Decimal("2.5"), "b": 8}) == fingerprint({"b": 8, "a": Decimal("2.5")})
    assert fingerprint({"a": Decimal("2.5")}) != fingerprint({"a": "2.5"})
    assert fingerprint({"a": Decimal128("2.5")}) != fingerprint({"a": "2.5"})


def test_provider_uris_accept_common_options_and_keep_auth_separate():
    postgres = target_url(
        "postgresql", "public",
        "postgres://reader:p%40ssword@pg.example.com/app?sslmode=require&channel_binding=require",
    )
    assert postgres.password == "p@ssword"
    assert postgres.query["sslmode"] == "require"
    mysql = target_url("mysql", "app", "mysql://reader:password@sql.example.com/app?ssl-mode=REQUIRED")
    assert mysql.query["ssl-mode"] == "REQUIRED"
    atlas = "mongodb+srv://reader:password@cluster.example.mongodb.net/app?retryWrites=true&w=majority&appName=Atlas&authSource=admin"
    assert target_url("mongodb", "app", atlas) == atlas
    assert target_url("mongodb", "app", atlas.replace("/app?", "/?")) == atlas
    with pytest.raises(PolicyError):
        target_url("mongodb", "another_database", atlas)
    writer = target_url("mongodb", "app", atlas.replace("reader:", "writer:").replace("appName=Atlas", "appName=Writer"))
    assert matching_targets("mongodb", atlas, writer)
    assert not matching_targets("mongodb", atlas, atlas.replace("reader:", "%72eader:"))
    with pytest.raises(PolicyError):
        target_url("mongodb", "app", atlas.replace("w=majority", "w=0"))
    with pytest.raises(PolicyError):
        target_url("mongodb", "app", atlas + "&tlsAllowInvalidCertificates=true")


def test_atlas_automatically_uses_tls_in_a_local_workspace(monkeypatch):
    captured = {}

    def fake_client(url, **kwargs):
        captured.update(kwargs)
        return {"app": object()}

    monkeypatch.setattr("app.connectors.AsyncMongoClient", fake_client)
    settings = Settings(credential_keys=Fernet.generate_key().decode(), allow_insecure_targets=True)
    url = "mongodb+srv://reader:password@cluster.example.mongodb.net/app?retryWrites=true&w=majority"
    MongoConnector("app", url, settings)
    assert captured["tls"] is True and captured["retryWrites"] is False
    with pytest.raises(PolicyError, match="Atlas requires TLS"):
        MongoConnector("app", url, settings, "local")


def test_postgres_normalizes_driver_options_and_honors_local_tls_mode(monkeypatch):
    calls = []
    monkeypatch.setattr("app.connectors.create_async_engine", lambda url, **kwargs: calls.append((url, kwargs)))
    settings = Settings(credential_keys=Fernet.generate_key().decode(), allow_insecure_targets=False)
    url = "postgresql://reader:password@pg.example.com/app?sslmode=require&channel_binding=require"
    SqlConnector("postgresql", "public", url, settings)
    assert not calls[0][0].query
    assert calls[0][1]["connect_args"]["sslmode"] == "require"
    assert calls[0][1]["connect_args"]["channel_binding"] == "require"
    SqlConnector("postgresql", "public", "postgresql://reader:password@host.docker.internal/app", settings, "local")
    assert calls[-1][1]["connect_args"]["sslmode"] == "prefer"
