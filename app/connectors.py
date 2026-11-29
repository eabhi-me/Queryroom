import asyncio
import hashlib
import json
import operator
import os
import ssl
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import UUID

from bson import ObjectId, json_util
from bson.decimal128 import Decimal128
from fastapi.encoders import jsonable_encoder
from psycopg import pq
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure
from sqlalchemy import column, delete, func, insert, inspect, select, table, text, update
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlglot import exp, parse_one

from app.config import Settings
from app.plans import ChangedTarget, Engine, FieldInfo, ObjectInfo, PolicyError, QueryPlan, TlsMode, label, resolve, valid_name


SQL_OPS = {
    "eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "lte": operator.le,
    "gt": operator.gt, "gte": operator.ge, "in": lambda field, value: field.in_(value),
    "is_null": lambda field, value: field.is_(None),
}
MONGO_OPS = {"eq": "$eq", "ne": "$ne", "lt": "$lt", "lte": "$lte", "gt": "$gt", "gte": "$gte", "in": "$in"}

POSTGRES_READABLE_COLUMNS = """
    SELECT table_info.relname, field_info.attname
    FROM pg_catalog.pg_class AS table_info
    JOIN pg_catalog.pg_namespace AS scope ON scope.oid = table_info.relnamespace
    JOIN pg_catalog.pg_attribute AS field_info ON field_info.attrelid = table_info.oid
    WHERE scope.nspname = :scope AND table_info.relkind IN ('r', 'p')
      AND field_info.attnum > 0 AND NOT field_info.attisdropped
      AND pg_catalog.has_schema_privilege(scope.oid, 'USAGE')
      AND pg_catalog.has_column_privilege(table_info.oid, field_info.attnum, 'SELECT')
"""

MYSQL_READABLE_COLUMNS = """
    SELECT field_info.TABLE_NAME, field_info.COLUMN_NAME
    FROM information_schema.COLUMNS AS field_info
    JOIN information_schema.TABLES AS table_info
      ON table_info.TABLE_SCHEMA = field_info.TABLE_SCHEMA AND table_info.TABLE_NAME = field_info.TABLE_NAME
    WHERE field_info.TABLE_SCHEMA = :scope AND table_info.TABLE_TYPE = 'BASE TABLE'
      AND FIND_IN_SET('select', LOWER(field_info.PRIVILEGES)) > 0
"""

POSTGRES_TLS_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
MYSQL_TLS_MODES = {"disabled", "preferred", "required", "verify_ca", "verify_identity"}
MONGO_URL_OPTIONS = {"authsource", "replicaset", "directconnection", "retrywrites", "w", "appname", "tls", "ssl"}


def scalar(value, field: FieldInfo):
    if isinstance(value, list):
        return [scalar(entry, field) for entry in value]
    if value is None:
        return value
    kind = field.type.upper()
    try:
        if kind.startswith(("NUMERIC", "DECIMAL")):
            number = Decimal(str(value))
            if not number.is_finite():
                raise ValueError
            return Decimal128(number) if kind == "DECIMAL128" else number
        if not isinstance(value, str):
            return value
        if kind == "OBJECTID":
            if not ObjectId.is_valid(value):
                raise ValueError
            return ObjectId(value)
        if kind == "UUID":
            return UUID(value)
        if kind == "DATE":
            return date.fromisoformat(value)
        if kind.startswith(("TIMESTAMP", "DATETIME")):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        if kind.startswith("TIME"):
            return time.fromisoformat(value)
    except (ValueError, InvalidOperation) as exc:
        raise PolicyError("A value does not match its field type") from exc
    return value


def encode_value(value):
    return jsonable_encoder(value, custom_encoder={
        Decimal: str, Decimal128: str, ObjectId: str, bytes: lambda data: f"[{len(data)} bytes]",
    })


def limit_rows(rows, settings: Settings, requested: int):
    collected = []
    size = 0
    for row in rows:
        record = encode_value(dict(row))
        size += len(json.dumps(record, ensure_ascii=False).encode())
        if len(collected) >= requested or size > settings.result_bytes:
            return collected, True
        collected.append(record)
    return collected, False


def fingerprint(record) -> str | None:
    if record is None:
        return None

    def native(value):
        if isinstance(value, Decimal):
            return {"$sql_decimal": str(value)}
        if isinstance(value, UUID):
            return {"$sql_uuid": str(value)}
        if isinstance(value, (date, time)) and not isinstance(value, datetime):
            return {"$sql_date_or_time": value.isoformat()}
        if isinstance(value, dict):
            return {key: native(item) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [native(item) for item in value]
        return value

    payload = json_util.dumps(native(dict(record)), sort_keys=True, json_options=json_util.CANONICAL_JSON_OPTIONS)
    return hashlib.sha256(payload.encode()).hexdigest()


def target_url(engine: Engine, namespace: str, dsn: str):
    dsn = dsn.strip()
    if engine == "mongodb":
        try:
            parsed = urlsplit(dsn)
            parameters = parse_qsl(parsed.query)
        except ValueError as exc:
            raise PolicyError("Invalid MongoDB connection URL") from exc
        if (
            parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc
            or not parsed.username or not parsed.password or parsed.path not in {"", "/", f"/{namespace}"} or parsed.fragment
        ):
            raise PolicyError("Use a MongoDB URL with a database user and the same database name as the Database field.")
        if any(key.lower() not in MONGO_URL_OPTIONS for key, _ in parameters):
            raise PolicyError("The MongoDB URL includes an unsupported connection option. Use the URL options listed in the database guide.")
        tls_values = {value.lower() for key, value in parameters if key.lower() in {"tls", "ssl"}}
        if len(tls_values) > 1 or tls_values - {"true", "false"}:
            raise PolicyError("Use a single true or false setting for TLS in the MongoDB URL.")
        if any(key.lower() == "w" and value not in {"majority", "1"} for key, value in parameters):
            raise PolicyError("Use w=majority or w=1 to require MongoDB to acknowledge writes.")
        return parsed._replace(path=f"/{namespace}").geturl()
    try:
        url = make_url(dsn)
    except Exception as exc:
        raise PolicyError("Invalid SQL connection URL") from exc
    allowed = {"postgres", "postgresql", "postgresql+psycopg"} if engine == "postgresql" else {"mysql", "mysql+asyncmy"}
    if (
        url.drivername not in allowed or not url.username or not url.password or not url.host
        or not url.database or (engine == "mysql" and url.database != namespace)
    ):
        raise PolicyError("Use a database URL with a username, password, host, and database name. For MySQL, match the Database field.")
    options = url.query
    if engine == "postgresql":
        if set(options) - {"sslmode", "channel_binding", "sslrootcert"}:
            raise PolicyError("PostgreSQL URLs support sslmode, channel_binding, and sslrootcert=system.")
        if options.get("sslmode", "prefer") not in POSTGRES_TLS_MODES or options.get("channel_binding", "prefer") not in {"disable", "prefer", "require"}:
            raise PolicyError("The PostgreSQL URL has an invalid TLS or channel binding option.")
        if options.get("sslrootcert", "system") != "system":
            raise PolicyError("Use sslrootcert=system or configure PGSSLROOTCERT on the API server for a custom CA.")
    else:
        mode = options.get("ssl-mode", options.get("sslmode", "preferred"))
        if set(options) - {"ssl-mode", "sslmode"} or len(options) > 1 or not isinstance(mode, str) or mode.lower() not in MYSQL_TLS_MODES:
            raise PolicyError("MySQL URLs support one ssl-mode value such as REQUIRED or VERIFY_IDENTITY.")
    return url.set(drivername="postgresql+psycopg" if engine == "postgresql" else "mysql+asyncmy")


def matching_targets(engine: Engine, read, write):
    if engine == "mongodb":
        first, second = urlsplit(read), urlsplit(write)
        first_hosts = first.netloc.rsplit("@", 1)[-1].lower()
        second_hosts = second.netloc.rsplit("@", 1)[-1].lower()

        def connection_options(url):
            return {key.lower(): value for key, value in parse_qsl(url.query) if key.lower() in {"replicaset", "directconnection"}}

        return (
            (first.scheme, first_hosts, first.path) == (second.scheme, second_hosts, second.path)
            and connection_options(first) == connection_options(second)
            and unquote(first.username or "") != unquote(second.username or "")
        )
    port = 5432 if engine == "postgresql" else 3306
    return (
        (read.host.lower(), read.port or port, read.database) == (write.host.lower(), write.port or port, write.database)
        and read.username != write.username
    )


class SqlConnector:
    def __init__(self, engine: Engine, namespace: str, dsn: str, settings: Settings, tls_mode: TlsMode = "auto"):
        self.kind = engine
        self.namespace = namespace
        self.settings = settings
        timeout = settings.query_timeout_ms / 1000
        url = target_url(engine, namespace, dsn)
        if engine == "postgresql":
            automatic = url.query.get("sslmode", "prefer" if settings.allow_insecure_targets else "verify-full")
            mode = automatic
            if tls_mode == "verify" or (tls_mode == "auto" and url.query.get("sslrootcert") == "system"):
                mode = "verify-full"
            elif tls_mode == "local":
                mode = "prefer"
            args = {"connect_timeout": max(2, int(timeout)), "sslmode": mode}
            if "channel_binding" in url.query:
                args["channel_binding"] = url.query["channel_binding"]
            if mode == "verify-full" and (
                url.query.get("sslrootcert") == "system" or (pq.version() >= 170000 and not os.getenv("PGSSLROOTCERT"))
            ):
                args["sslrootcert"] = "system"
        else:
            args = {"connect_timeout": timeout}
            requested = url.query.get("ssl-mode", url.query.get("sslmode", "")).lower()
            explicit_tls = requested in {"required", "verify_ca", "verify_identity"}
            if tls_mode == "verify" or (tls_mode == "auto" and (explicit_tls or (requested != "disabled" and not settings.allow_insecure_targets))):
                args["ssl"] = ssl.create_default_context()
        self.engine = create_async_engine(
            url.set(query={}), poolclass=NullPool, connect_args=args,
            hide_parameters=True,
        )

    async def close(self):
        await self.engine.dispose()

    async def limits(self, connection, *, read_only: bool):
        timeout = self.settings.query_timeout_ms
        if self.kind == "postgresql":
            if read_only:
                await connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            await connection.exec_driver_sql(f"SET LOCAL statement_timeout = {timeout}")
            await connection.exec_driver_sql(f"SET LOCAL lock_timeout = {timeout}")
            await connection.exec_driver_sql("SET LOCAL search_path = pg_catalog")
        else:
            if read_only:
                await connection.exec_driver_sql("START TRANSACTION READ ONLY")
            await connection.exec_driver_sql(f"SET SESSION MAX_EXECUTION_TIME = {timeout}")
            await connection.exec_driver_sql(f"SET SESSION innodb_lock_wait_timeout = {max(1, timeout // 1000)}")

    async def catalog(self, allowed: dict[str, list[str]] | None):
        def reflect(connection):
            inspector = inspect(connection)
            names = {name for name in inspector.get_table_names(schema=self.namespace) if valid_name(name)}
            if allowed is None:
                statement = POSTGRES_READABLE_COLUMNS if self.kind == "postgresql" else MYSQL_READABLE_COLUMNS
                columns_by_table = defaultdict(set)
                for name, column_name in connection.execute(text(statement), {"scope": self.namespace}):
                    if name in names and valid_name(column_name):
                        columns_by_table[name].add(column_name)
            else:
                columns_by_table = {name: set(fields) for name, fields in allowed.items() if name in names}
            if not columns_by_table:
                return {}
            scope = {"schema": self.namespace, "filter_names": list(columns_by_table)}
            reflected_columns = inspector.get_multi_columns(**scope)
            primary_keys = inspector.get_multi_pk_constraint(**scope)
            foreign_keys = inspector.get_multi_foreign_keys(**scope)
            engines = {}
            if self.kind == "mysql":
                storage_rows = connection.execute(text(
                    "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=:scope"
                ), {"scope": self.namespace})
                engines = {name: engine for name, engine in storage_rows}
            result = {}
            for name, permitted in sorted(columns_by_table.items()):
                table_key = (self.namespace, name)
                columns = {
                    item["name"]: FieldInfo(type=str(item["type"]), nullable=item["nullable"])
                    for item in reflected_columns.get(table_key, [])
                    if valid_name(item["name"]) and (not permitted or item["name"] in permitted)
                }
                if not columns:
                    continue
                primary = primary_keys.get(table_key, {}).get("constrained_columns") or []
                transactional = self.kind != "mysql" or str(engines.get(name)).lower() == "innodb"
                result[name] = ObjectInfo(
                    fields=columns, primary_key=primary if set(primary) <= columns.keys() else [],
                    transactional=transactional,
                )
            for name, schema in result.items():
                for fk in foreign_keys.get((self.namespace, name), []):
                    referred = fk["referred_table"]
                    if referred not in result or fk["referred_schema"] not in {None, self.namespace}:
                        continue
                    if len(fk["constrained_columns"]) != 1 or len(fk["referred_columns"]) != 1:
                        continue
                    source, target = fk["constrained_columns"][0], fk["referred_columns"][0]
                    if source in schema.fields and target in result[referred].fields:
                        schema.relations.append({"object": referred, "source": source, "target": target})
                        result[referred].relations.append({"object": name, "source": target, "target": source})
            return result

        async with asyncio.timeout(self.settings.query_timeout_ms / 1000):
            async with self.engine.begin() as connection:
                await self.limits(connection, read_only=True)
                return await connection.run_sync(reflect)

    def tables(self, plan, catalog):
        return {
            name: table(name, *(column(field) for field in catalog[name].fields), schema=self.namespace)
            for name in [plan.object, *(join.object for join in plan.joins)]
        }

    def statement(self, plan: QueryPlan, catalog, row_limit: int):
        tables = self.tables(plan, catalog)
        base = tables[plan.object]

        def col(field):
            name, key, _ = resolve(field, plan.object, catalog)
            return tables[name].c[key]

        clauses = [
            SQL_OPS[item.op](col(item.field), scalar(item.value, resolve(item.field, plan.object, catalog)[2]))
            for item in plan.filters
        ]
        values = {key: scalar(value, catalog[plan.object].fields[key]) for key, value in plan.values.items()}
        if plan.operation != "select":
            if plan.operation == "insert":
                statement = insert(base).values(values)
            elif plan.operation == "update":
                statement = update(base).where(*clauses).values(values)
            else:
                statement = delete(base).where(*clauses)
            if self.kind == "postgresql":
                key = catalog[plan.object].primary_key[0]
                statement = statement.returning(base.c[key])
            return statement
        relation = base
        for join in plan.joins:
            joined = tables[join.object]
            relation = relation.join(joined, base.c[join.source_field] == joined.c[join.target_field])
        group = [col(field) for field in plan.group_by]
        projection = [col(field).label(label(field)) for field in plan.group_by or plan.fields]
        if plan.aggregates:
            projection += [
                getattr(func, aggregate.function)(*([col(aggregate.field)] if aggregate.field else [])).label(aggregate.alias)
                for aggregate in plan.aggregates
            ]
        if not projection:
            projection = list(base.c)
        statement = select(*projection).select_from(relation).where(*clauses).group_by(*group)
        result_columns = dict(zip((expr.name for expr in projection), projection))
        for order in plan.order_by:
            sort_column = result_columns[order.field] if plan.aggregates else col(order.field)
            statement = statement.order_by(sort_column.desc() if order.direction == "desc" else sort_column.asc())
        return statement.limit(row_limit)

    def preview(self, plan: QueryPlan, catalog):
        limit = min(plan.limit or self.settings.row_limit, self.settings.row_limit)
        statement = self.statement(plan, catalog, limit)
        dialect = postgresql.dialect(paramstyle="named") if self.kind == "postgresql" else mysql.dialect(paramstyle="named")
        compiled = statement.compile(dialect=dialect, compile_kwargs={"render_postcompile": True})
        ast = parse_one(str(compiled), read="postgres" if self.kind == "postgresql" else "mysql")
        operations = {"select": exp.Select, "insert": exp.Insert, "update": exp.Update, "delete": exp.Delete}
        if not isinstance(ast, operations[plan.operation]):
            raise PolicyError("The generated SQL failed dialect validation")
        return {"statement": str(compiled), "parameters": encode_value(compiled.params)}

    async def read(self, plan: QueryPlan, catalog):
        limit = min(plan.limit or self.settings.row_limit, self.settings.row_limit)
        async with asyncio.timeout(self.settings.query_timeout_ms / 1000):
            async with self.engine.begin() as connection:
                await self.limits(connection, read_only=True)
                async with connection.stream(self.statement(plan, catalog, limit + 1)) as cursor:
                    records = await cursor.mappings().fetchmany(limit + 1)
                    return limit_rows(records, self.settings, limit)

    def target(self, plan, catalog, *, lock=False):
        base = self.tables(plan, catalog)[plan.object]
        key = catalog[plan.object].primary_key[0]
        value = plan.values[key] if plan.operation == "insert" else plan.filters[0].value
        statement = select(base).where(base.c[key] == scalar(value, catalog[plan.object].fields[key]))
        return statement.with_for_update() if lock else statement

    async def snapshot(self, plan, catalog):
        async with asyncio.timeout(self.settings.query_timeout_ms / 1000):
            async with self.engine.begin() as connection:
                await self.limits(connection, read_only=True)
                result = await connection.execute(self.target(plan, catalog))
                current = result.mappings().one_or_none()
                return fingerprint(current), encode_value(dict(current)) if current else None

    async def write(self, plan, catalog, expected):
        async with asyncio.timeout(self.settings.query_timeout_ms / 1000):
            async with self.engine.begin() as connection:
                await self.limits(connection, read_only=False)
                result = await connection.execute(self.target(plan, catalog, lock=True))
                if fingerprint(result.mappings().one_or_none()) != expected:
                    raise ChangedTarget("The target has changed. Submit a fresh request.")
                result = await connection.execute(self.statement(plan, catalog, 1))
                affected = len(result.fetchmany(2)) if self.kind == "postgresql" else result.rowcount
                if affected != 1:
                    raise ChangedTarget("The write did not affect exactly one record.")
                return affected


class MongoConnector:
    def __init__(self, namespace: str, dsn: str, settings: Settings, tls_mode: TlsMode = "auto"):
        self.settings = settings
        url = target_url("mongodb", namespace, dsn)
        parsed = urlsplit(url)
        flags = {key.lower(): value.lower() for key, value in parse_qsl(parsed.query)}
        uri_tls = flags.get("tls", flags.get("ssl"))
        atlas = (parsed.hostname or "").rstrip(".").lower().endswith(".mongodb.net")
        if atlas and (tls_mode == "local" or uri_tls == "false"):
            raise PolicyError("MongoDB Atlas requires TLS. Choose Automatic or Verify TLS and remove tls=false.")
        tls = parsed.scheme == "mongodb+srv" or atlas or not settings.allow_insecure_targets
        if uri_tls is not None:
            tls = uri_tls == "true"
        if tls_mode != "auto":
            tls = tls_mode == "verify"
        self.client = AsyncMongoClient(
            url, tls=tls,
            timeoutMS=settings.query_timeout_ms, retryWrites=False,
        )
        self.database = self.client[namespace]

    async def close(self):
        await self.client.close()

    async def catalog(self, allowed: dict[str, list[str]] | None):
        filters = {"type": "collection"}
        if allowed is not None:
            filters["name"] = {"$in": list(allowed)}

        async def list_collections(**options):
            cursor = await self.database.list_collections(filter=filters, **options)
            async with cursor:
                return {item["name"]: item.get("options", {}) async for item in cursor if valid_name(item["name"])}

        try:
            collections = await list_collections()
        except OperationFailure as exc:
            if allowed is not None or exc.code != 13:
                raise
            collections = await list_collections(nameOnly=True, authorizedCollections=True)
        result = {}
        type_names = {"objectId": "ObjectId", "decimal": "Decimal128", "date": "datetime"}
        for name, options in sorted(collections.items()):
            permitted = set(allowed[name]) if allowed is not None else set()
            validator = options.get("validator", {}).get("$jsonSchema", {})
            fields = {}
            for field, details in validator.get("properties", {}).items():
                if valid_name(field) and (not permitted or field in permitted):
                    kind = details.get("bsonType", "unknown")
                    kind = type_names.get(kind, kind) if isinstance(kind, str) else "mixed"
                    fields[field] = FieldInfo(type=kind, nullable=field not in validator.get("required", []))
            projection = {field: 1 for field in permitted} if permitted else None
            try:
                cursor = self.database[name].find(projection=projection).limit(20).max_time_ms(self.settings.query_timeout_ms)
                async with cursor:
                    async for document in cursor:
                        for field, value in document.items():
                            if value is not None and valid_name(field) and (not permitted or field in permitted):
                                fields.setdefault(field, FieldInfo(type=type(value).__name__))
            except OperationFailure as exc:
                if allowed is not None or exc.code != 13:
                    raise
                continue
            if not permitted or "_id" in permitted:
                fields.setdefault("_id", FieldInfo(type="ObjectId", nullable=False))
            if fields:
                result[name] = ObjectInfo(fields=fields, primary_key=["_id"] if "_id" in fields else [])
        return result

    def predicates(self, plan, catalog):
        fields = catalog[plan.object].fields
        clauses = [
            {item.field: {MONGO_OPS[item.op]: scalar(item.value, fields[item.field])}}
            if item.op != "is_null" else {item.field: {"$eq": None}} for item in plan.filters
        ]
        return {"$and": clauses} if clauses else {}

    def pipeline(self, plan, catalog, limit):
        filters = self.predicates(plan, catalog)
        operations = [{"$match": filters}] if filters else []
        order = {order.field: -1 if order.direction == "desc" else 1 for order in plan.order_by}
        if plan.aggregates:
            group = {"_id": {name: f"${name}" for name in plan.group_by} or None}
            projection = {"_id": 0, **{name: f"$_id.{name}" for name in plan.group_by}}
            for aggregate in plan.aggregates:
                if aggregate.function == "count":
                    term = 1 if aggregate.field is None else {
                        "$cond": [{"$ne": [{"$ifNull": [f"${aggregate.field}", None]}, None]}, 1, 0]
                    }
                    group[aggregate.alias] = {"$sum": term}
                else:
                    group[aggregate.alias] = {f"${aggregate.function}": f"${aggregate.field}"}
                projection[aggregate.alias] = 1
            operations.extend([{"$group": group}, {"$project": projection}])
        if order:
            operations.append({"$sort": order})
        operations.append({"$limit": limit})
        if not plan.aggregates:
            projection = dict.fromkeys(plan.fields or catalog[plan.object].fields, 1)
            projection.setdefault("_id", 0)
            operations.append({"$project": projection})
        return operations

    def write_values(self, plan, catalog):
        return {key: scalar(value, catalog[plan.object].fields[key]) for key, value in plan.values.items()}

    def preview(self, plan: QueryPlan, catalog):
        limit = min(plan.limit or self.settings.row_limit, self.settings.row_limit)
        if plan.operation == "select":
            statement = {"collection": plan.object, "pipeline": self.pipeline(plan, catalog, limit)}
        else:
            statement = {"collection": plan.object, "operation": plan.operation}
            if plan.filters:
                statement["filter"] = self.predicates(plan, catalog)
            if plan.values:
                statement["values"] = self.write_values(plan, catalog)
        return {"statement": json_util.dumps(statement, indent=2), "parameters": {}}

    async def read(self, plan, catalog):
        limit = min(plan.limit or self.settings.row_limit, self.settings.row_limit)
        cursor = await self.database[plan.object].aggregate(
            self.pipeline(plan, catalog, limit + 1), maxTimeMS=self.settings.query_timeout_ms,
        )
        async with cursor:
            rows = await cursor.to_list(length=limit + 1)
        if not rows and plan.aggregates and not plan.group_by:
            rows = [{item.alias: 0 if item.function == "count" else None for item in plan.aggregates}]
        return limit_rows(rows, self.settings, limit)

    def target(self, plan, catalog):
        value = self.write_values(plan, catalog)["_id"] if plan.operation == "insert" else scalar(
            plan.filters[0].value, catalog[plan.object].fields["_id"],
        )
        return {"_id": value}

    async def snapshot(self, plan, catalog):
        current = await self.database[plan.object].find_one(self.target(plan, catalog))
        visible = {key: value for key, value in current.items() if key in catalog[plan.object].fields} if current else None
        return fingerprint(current), encode_value(visible)

    async def write(self, plan, catalog, expected):
        collection = self.database[plan.object]
        target = self.target(plan, catalog)
        current = await collection.find_one(target)
        if fingerprint(current) != expected:
            raise ChangedTarget("The target has changed. Submit a fresh request.")
        if plan.operation == "insert":
            await collection.insert_one(self.write_values(plan, catalog))
            return 1
        target["$expr"] = {"$eq": ["$$ROOT", {"$literal": current}]}
        if plan.operation == "update":
            result = await collection.update_one(target, {"$set": self.write_values(plan, catalog)})
            affected = result.matched_count
        else:
            result = await collection.delete_one(target)
            affected = result.deleted_count
        if affected != 1:
            raise ChangedTarget("The target changed during execution.")
        return affected


def connector(engine: Engine, namespace: str, dsn: str, settings: Settings, tls_mode: TlsMode = "auto"):
    if engine == "mongodb":
        return MongoConnector(namespace, dsn, settings, tls_mode)
    return SqlConnector(engine, namespace, dsn, settings, tls_mode)
