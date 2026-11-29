import hashlib
import hmac
import json
import re
from collections import Counter
from datetime import date, datetime, time
from math import isfinite
from typing import Annotated
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import decrypt, encrypt, get_catalog, locked_connection, open_connector
from app.models import QueryCacheSettings, QueryRun, SavedQuery, User
from app.plans import PolicyError, QueryPlan, resolve, validate_plan
from app.security import admin_user, audit, connection_access, db_session


router = APIRouter(prefix="/api/query-reuse")
PARAMETER = re.compile(r"\{([A-Za-z_][A-Za-z_0-9]{0,31})\}")
RELATIVE_TIME = re.compile(
    r"\b(?:today|yesterday|tomorrow|tonight|now|ago|ytd|qtd|mtd|"
    r"(?:last|next|this|current|previous|past|rolling)\s+(?:\d+\s+)?"
    r"(?:seconds?|minutes?|hours?|days?|weeks?|months?|quarters?|years?|weekends?)|"
    r"(?:year|quarter|month)\s+to\s+date)\b", re.IGNORECASE,
)


class CacheInput(BaseModel):
    enabled: bool
    ttl_minutes: int = Field(ge=5, le=10080)
    clear: bool = False


class MappingInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    aliases: list[Annotated[str, Field(min_length=3, max_length=160)]] = Field(min_length=1, max_length=8)
    plan: QueryPlan
    enabled: bool = True


def cache_view(record, request):
    return {
        "enabled": record.enabled if record else True,
        "ttl_minutes": record.ttl_minutes if record else 1440,
        "available": request.app.state.redis is not None,
    }


@router.get("/cache")
async def cache_settings(request: Request, _admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session)):
    return cache_view(await db.get(QueryCacheSettings, 1), request)


@router.put("/cache")
async def save_cache(
    data: CacheInput, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    record = await db.scalar(select(QueryCacheSettings).where(QueryCacheSettings.id == 1).with_for_update())
    if not record:
        record = QueryCacheSettings(id=1, enabled=True, ttl_minutes=1440, version=1)
        db.add(record)
    if (record.enabled, record.ttl_minutes) != (data.enabled, data.ttl_minutes) or data.clear:
        record.version += 1
    record.enabled, record.ttl_minutes = data.enabled, data.ttl_minutes
    audit(db, "query_cache.cleared" if data.clear else "query_cache.settings_saved", admin.id)
    await db.commit()
    return cache_view(record, request)


async def cache_address(request, db, user, connection, question, schema_version, writes_allowed):
    if request.app.state.redis is None or RELATIVE_TIME.search(question):
        return None, 0
    record = await db.get(QueryCacheSettings, 1)
    if record and not record.enabled:
        return None, 0
    version = record.version if record else 1
    ttl = (record.ttl_minutes if record else 1440) * 60
    settings = request.app.state.settings
    scope = json.dumps([version, user.id, connection.id, connection.revision, schema_version, writes_allowed, question])
    secret = settings.credential_keys.get_secret_value().split(",")[0].strip().encode()
    digest = hmac.new(secret, scope.encode(), hashlib.sha256).hexdigest()
    return "dbw:query-plan:" + digest, ttl


def stable_read(plan, catalog, question):
    if plan.operation != "select":
        return False
    for item in plan.filters:
        _, _, info = resolve(item.field, plan.object, catalog)
        if parameter_type(info.type) in {"date", "datetime", "time"} and item.value is not None:
            values = item.value if isinstance(item.value, list) else [item.value]
            if any(not isinstance(value, str) or value not in question for value in values):
                return False
    return True


async def cached_plan(request, key, catalog, engine):
    if key is None:
        return None
    try:
        encrypted = await request.app.state.redis.get(key)
        if encrypted is not None:
            value = encrypted.decode() if isinstance(encrypted, bytes) else encrypted
            plan = QueryPlan.model_validate(decrypt(request.app.state.settings, value))
            validate_plan(plan, catalog, engine, False)
            return plan
    except (RedisError, InvalidToken, ValueError):
        pass
    return None


async def cache_plan(request, key, ttl, plan):
    if key is not None:
        try:
            await request.app.state.redis.set(
                key, encrypt(request.app.state.settings, plan.model_dump()), ex=ttl,
            )
        except RedisError:
            pass


def alias_text(value):
    return " ".join(value.split())


def alias_pattern(alias):
    parts = PARAMETER.split(alias)
    if "{" in "".join(parts[::2]) or "}" in "".join(parts[::2]):
        raise PolicyError("Use braces only for parameter names such as {status}.")
    names = parts[1::2]
    if len(names) > 3 or len(set(names)) != len(names) or any(not part.strip() for part in parts[2:-1:2]):
        raise PolicyError("Use up to three distinct parameters separated by words or punctuation.")
    if names and not any(char.isalnum() for literal in parts[::2] for char in literal):
        raise PolicyError("Include words before or after the query parameter.")
    expression = "".join(
        r"\s+".join(map(re.escape, part.split(" "))) if index % 2 == 0 else f"(?P<{part}>[^\r\n]{{1,120}}?)"
        for index, part in enumerate(parts)
    )
    return re.compile(expression, re.IGNORECASE), set(names)


def parameter_type(type_name):
    value = type_name.lower()
    if value.startswith("date") and not value.startswith("datetime"):
        return "date"
    if value.startswith(("datetime", "timestamp")):
        return "datetime"
    if value.startswith("time"):
        return "time"
    if value.startswith(("bool", "tinyint(1)")):
        return "boolean"
    integer_type = re.split(r"[\s(]", value, maxsplit=1)[0]
    if integer_type in {"int", "int32", "int64", "integer", "tinyint", "smallint", "mediumint", "bigint", "serial", "bigserial", "smallserial", "long"}:
        return "integer"
    if value.startswith(("numeric", "decimal")):
        return "decimal"
    if value.startswith(("double", "float", "real")):
        return "number"
    return "text"


TEST_VALUES = {
    "boolean": True, "integer": 1, "number": 1.0, "decimal": "1.0",
    "date": "2026-01-01", "datetime": "2026-01-01T00:00:00", "time": "00:00:00", "text": "sample",
    "objectid": "000000000000000000000001", "uuid": "00000000-0000-0000-0000-000000000001",
}


def template_types(plan, catalog):
    variables = {}
    for item in plan.filters:
        if not isinstance(item.value, str) or not (match := PARAMETER.fullmatch(item.value)):
            continue
        _, _, info = resolve(item.field, plan.object, catalog)
        kind = parameter_type(info.type)
        if info.type.lower() == "objectid":
            kind = "objectid"
        if info.type.lower() == "uuid":
            kind = "uuid"
        name = match[1]
        if name in variables and variables[name] != kind:
            raise PolicyError("A parameter must use the same field type in every filter.")
        variables[name] = kind
    return variables


def parameter_value(raw, kind):
    raw = raw.strip()
    if not raw:
        raise ValueError("A query parameter is empty")
    if kind == "integer":
        return int(raw)
    if kind in {"number", "decimal"}:
        value = float(raw)
        if not isfinite(value):
            raise ValueError("Expected a finite number")
        return value if kind == "number" else raw
    if kind == "boolean":
        if raw.lower() not in {"true", "false"}:
            raise ValueError("Expected true or false")
        return raw.lower() == "true"
    if kind == "date":
        return date.fromisoformat(raw).isoformat()
    if kind == "datetime":
        return datetime.fromisoformat(raw).isoformat()
    if kind == "time":
        return time.fromisoformat(raw).isoformat()
    if kind == "objectid" and not re.fullmatch(r"[0-9a-fA-F]{24}", raw):
        raise ValueError("Expected a MongoDB ObjectId")
    if kind == "uuid":
        return str(UUID(raw))
    return raw


def bind_template(plan, values):
    payload = plan.model_dump()
    for item in payload["filters"]:
        value = item["value"]
        if isinstance(value, str) and (match := PARAMETER.fullmatch(value)):
            item["value"] = values[match[1]]
    return QueryPlan.model_validate(payload)


def mapping_view(record, settings):
    return {
        "id": record.id, "name": record.name, "enabled": record.enabled, "hit_count": record.hit_count,
        **decrypt(settings, record.definition_secret),
    }


async def match_saved_query(db, settings, connection, catalog, question):
    if len(question) > 600:
        return None, None
    rows = await db.scalars(select(SavedQuery).where(
        SavedQuery.connection_id == connection.id, SavedQuery.enabled.is_(True),
    ))
    exact = []
    templates = []
    for entry in rows:
        definition = decrypt(settings, entry.definition_secret)
        for alias in definition["aliases"]:
            expression, names = alias_pattern(alias)
            matched = expression.fullmatch(question.strip())
            if not matched:
                continue
            try:
                plan = QueryPlan.model_validate(definition["plan"])
                variables = template_types(plan, catalog)
                values = {name: parameter_value(matched[name], kind) for name, kind in variables.items()}
                bound = bind_template(plan, values)
                validate_plan(bound, catalog, connection.engine, False)
            except (PolicyError, ValueError, KeyError, IndexError):
                continue
            (templates if names else exact).append((entry.id, bound))
    matches = exact or templates
    if not matches:
        return None, None
    if any(entry_id != matches[0][0] or plan != matches[0][1] for entry_id, plan in matches):
        raise PolicyError("Several saved queries match. Try a more specific phrase.")
    return matches[0]


async def get_connection(db, connection_id):
    connection = await locked_connection(db, connection_id)
    if not connection:
        raise HTTPException(404, "Connection not found")
    return connection


@router.get("/connections/{connection_id}/mappings")
async def mappings(
    connection_id: str, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    await connection_access(db, admin, connection_id)
    records = await db.scalars(select(SavedQuery).where(SavedQuery.connection_id == connection_id)
                              .order_by(SavedQuery.hit_count.desc(), SavedQuery.name))
    return [mapping_view(item, request.app.state.settings) for item in records]


async def store_mapping(data, request, admin, db, connection_id, mapping_id=None):
    connection = await get_connection(db, connection_id)
    record = await db.get(SavedQuery, mapping_id) if mapping_id else None
    if mapping_id and (not record or record.connection_id != connection_id):
        raise HTTPException(404, "Saved query not found")
    if data.plan.operation != "select":
        raise HTTPException(422, "Saved query mappings support read-only plans.")
    name = data.name.strip()
    aliases = [alias_text(alias) for alias in data.aliases]
    if not name or any(len(alias) < 3 for alias in aliases) or len({alias.casefold() for alias in aliases}) != len(aliases):
        raise HTTPException(422, "Enter a name and distinct phrases of at least three characters.")
    existing = list(await db.scalars(select(SavedQuery).where(SavedQuery.connection_id == connection_id)))
    if not record and len(existing) >= 100:
        raise HTTPException(422, "This connection already has 100 saved queries.")
    settings = request.app.state.settings
    for item in existing:
        if record and item.id == record.id:
            continue
        other = decrypt(settings, item.definition_secret)["aliases"]
        if {alias.casefold() for alias in aliases} & {alias.casefold() for alias in other}:
            raise HTTPException(409, "A saved query already uses one of these phrases.")
    try:
        catalog = await get_catalog(request, connection)
        variables = template_types(data.plan, catalog)
        for alias in aliases:
            if alias_pattern(alias)[1] != variables.keys():
                raise PolicyError("Each phrase must use the same parameters as the query filters.")
        sample = bind_template(data.plan, {key: TEST_VALUES[kind] for key, kind in variables.items()})
        validate_plan(sample, catalog, connection.engine, False)
        target = open_connector(settings, connection)
        try:
            target.preview(sample, catalog)
        finally:
            await target.close()
    except PolicyError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, "Could not validate this read-only plan against the connection.") from exc
    if record is None:
        record = SavedQuery(connection_id=connection_id)
        db.add(record)
    record.name, record.enabled = name, data.enabled
    record.definition_secret = encrypt(settings, {"aliases": aliases, "plan": data.plan.model_dump(exclude_defaults=True)})
    audit(db, "saved_query.saved", admin.id, connection_id)
    await db.commit()
    return mapping_view(record, settings)


@router.post("/connections/{connection_id}/mappings", status_code=201)
async def create_mapping(
    connection_id: str, data: MappingInput, request: Request,
    admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    return await store_mapping(data, request, admin, db, connection_id)


@router.put("/connections/{connection_id}/mappings/{mapping_id}")
async def edit_mapping(
    connection_id: str, mapping_id: str, data: MappingInput, request: Request,
    admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    return await store_mapping(data, request, admin, db, connection_id, mapping_id)


@router.delete("/connections/{connection_id}/mappings/{mapping_id}", status_code=204)
async def delete_mapping(
    connection_id: str, mapping_id: str, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    await get_connection(db, connection_id)
    record = await db.get(SavedQuery, mapping_id)
    if not record or record.connection_id != connection_id:
        raise HTTPException(404, "Saved query not found")
    await db.delete(record)
    audit(db, "saved_query.deleted", admin.id, connection_id)
    await db.commit()


@router.get("/connections/{connection_id}/suggestions")
async def suggestions(
    connection_id: str, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    await connection_access(db, admin, connection_id)
    settings = request.app.state.settings
    records = await db.scalars(select(QueryRun).where(
        QueryRun.connection_id == connection_id, QueryRun.user_id == admin.id, QueryRun.operation == "select",
        QueryRun.status == "succeeded", QueryRun.plan_source.in_(["model", "cache"]),
    ).order_by(QueryRun.created_at.desc()).limit(100))
    counts = Counter()
    examples = {}
    for record in records:
        question = decrypt(settings, record.prompt_secret)
        if RELATIVE_TIME.search(question) or not 3 <= len(question) <= 160 or any(char in question for char in "{}"):
            continue
        counts[question] += 1
        examples.setdefault(question, record)
    return [
        {
            "question": question, "count": count,
            "plan": QueryPlan.model_validate(decrypt(settings, examples[question].plan_secret)).model_dump(exclude_defaults=True),
        }
        for question, count in counts.most_common(12)
    ]
