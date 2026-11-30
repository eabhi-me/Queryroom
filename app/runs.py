from datetime import timedelta
from time import perf_counter
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import can_write_target, decrypt, encrypt, get_catalog, locked_connection, open_connector, rate_limit, router
from app.config import now
from app.connection_errors import connection_error
from app.connectors import fingerprint
from app.manual_sql import plan_from_sql
from app.model_settings import configured_target
from app.models import Connection, Grant, QueryRun, SavedQuery, User
from app.plans import ChangedTarget, Name, PolicyError, QueryPlan, Scalar, validate_plan
from app.query_reuse import cache_address, cache_plan, cached_plan, match_saved_query, stable_read
from app.security import audit, connection_access, current_user, db_session
from app.workflows import generation_failure, make_generator, pause_for_review, record_decision


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=2000)


class Decision(BaseModel):
    decision: Literal["approve", "reject"]


class EditorInput(BaseModel):
    source_run_id: str | None = Field(default=None, max_length=36)


class SqlInput(EditorInput):
    format: Literal["sql"]
    statement: str = Field(min_length=1, max_length=16000)
    parameters: dict[Name, Scalar] = Field(default_factory=dict, max_length=256)


class PlanInput(EditorInput):
    format: Literal["plan"]
    plan: QueryPlan


ManualInput = Annotated[SqlInput | PlanInput, Field(discriminator="format")]


def display_time(value):
    return value.isoformat() + "Z" if value else None


def view(run, settings, *, details=False, include_question=False, connection_revision=None):
    status = run.status
    message = run.outcome_message
    if status == "pending":
        if run.expires_at and run.expires_at <= now():
            status, message = "expired", "The request expired before it was reviewed."
        elif connection_revision is not None and run.connection_revision != connection_revision:
            status, message = "stale", "The connection configuration changed. Submit a fresh request."
    result = {
        "id": run.id, "connection_id": run.connection_id, "user_id": run.user_id, "operation": run.operation,
        "status": status, "created_at": display_time(run.created_at), "expires_at": display_time(run.expires_at),
        "generation_ms": run.generation_ms, "execution_ms": run.execution_ms, "row_count": run.row_count,
        "outcome_message": message, "plan_source": run.plan_source,
    }
    if details:
        result["preview"] = decrypt(settings, run.preview_secret)
        result["preview"].pop("schema_signature", None)
        result["preview"].pop("cache_address", None)
    if include_question:
        result["question"] = decrypt(settings, run.prompt_secret)
    return result


def can_read(user, roles):
    return user.is_admin or bool(roles & {"reader", "requester"})


async def load_run(db, user, run_id, *, review=False):
    run = await db.get(QueryRun, run_id)
    if not run:
        raise HTTPException(404, "Query not found")
    connection, roles = await connection_access(db, user, run.connection_id)
    visible = (run.user_id == user.id and can_read(user, roles)) or (
        review and "approver" in roles and run.operation != "select" and run.expires_at is not None
        and run.connection_revision == connection.revision
    )
    if not visible:
        raise HTTPException(404, "Query not found")
    return run, connection, roles


async def runtime_plan(request, connection, run):
    settings = request.app.state.settings
    if connection.revision != run.connection_revision:
        raise ChangedTarget("The connection configuration changed. Generate a fresh query.")
    plan = QueryPlan.model_validate(decrypt(settings, run.plan_secret))
    catalog = await get_catalog(request, connection)
    saved = decrypt(settings, run.preview_secret)
    if saved.get("schema_signature") != schema_signature(catalog, plan):
        raise ChangedTarget("The database schema changed. Generate a fresh query.")
    try:
        validate_plan(plan, catalog, connection.engine, can_write_target(settings, connection))
    except PolicyError as exc:
        raise ChangedTarget("The database schema or query policy changed. Generate a fresh query.") from exc
    return plan, catalog


def schema_signature(catalog, plan=None):
    objects = [plan.object, *(join.object for join in plan.joins)] if plan else catalog
    selected = {}
    for name in objects:
        if name in catalog:
            data = catalog[name].model_dump()
            data["relations"] = sorted(data["relations"], key=lambda item: (item["object"], item["source"], item["target"]))
            selected[name] = data
    return fingerprint(selected)


async def claim(db, run, actor, previous, state, action, **values):
    conditions = [QueryRun.id == run.id, QueryRun.status == previous]
    if previous == "pending":
        conditions.append(QueryRun.expires_at > now())
    result = await db.execute(update(QueryRun).where(*conditions).values(status=state, **values))
    if result.rowcount != 1:
        raise HTTPException(409, "This request has already changed or expired")
    audit(db, action, actor.id, run.connection_id, run.id)
    await db.commit()


async def finish(db, run, actor, status, elapsed, count=None, *, message=None):
    await db.execute(
        update(QueryRun).where(QueryRun.id == run.id, QueryRun.status == "executing")
        .values(status=status, execution_ms=elapsed, row_count=count, outcome_message=message)
    )
    audit(db, f"query.{status}", actor.id, run.connection_id, run.id)
    await db.commit()
    await db.refresh(run)


def elapsed_ms(started):
    return round((perf_counter() - started) * 1000)


async def propose_query(request, db, user, connection, catalog, question, writes_allowed):
    settings = request.app.state.settings
    target = await configured_target(db, settings)
    try:
        generator = make_generator(settings, target) if target else request.app.state.generator
        state = await generator.ainvoke({
            "question": question, "engine": connection.engine, "write_enabled": writes_allowed,
            "schema": {name: fields.model_dump() for name, fields in catalog.items()},
        })
        return state["proposal"]
    except Exception as exc:
        audit(db, "query.generation_failed", user.id, connection.id)
        await db.commit()
        status, message = generation_failure(exc, target.provider if target else "openai")
        raise HTTPException(status, message) from exc


async def draft_catalog(request, db, user, connection):
    try:
        catalog = await get_catalog(request, connection)
    except Exception as exc:
        audit(db, "query.introspection_failed", user.id, connection.id)
        await db.commit()
        raise HTTPException(502, connection_error(exc, connection.engine)) from None
    if not catalog:
        raise HTTPException(422, "No configured fields were found in the database")
    return catalog


async def save_draft(
    request, db, user, connection, roles, catalog, plan, *,
    question, source, started, cache_key=None, mapping_id=None,
):
    settings = request.app.state.settings
    try:
        validate_plan(plan, catalog, connection.engine, can_write_target(settings, connection) and "requester" in roles)
        target = open_connector(settings, connection)
        try:
            preview = target.preview(plan, catalog)
            preview["schema_signature"] = schema_signature(catalog, plan)
            if source == "model" and cache_key and stable_read(plan, catalog, question):
                preview["cache_address"] = cache_key
        finally:
            await target.close()
    except PolicyError as exc:
        audit(db, "query.policy_denied", user.id, connection.id)
        await db.commit()
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        audit(db, "query.validation_failed", user.id, connection.id)
        await db.commit()
        raise HTTPException(422, "The query could not be validated") from exc
    run = QueryRun(
        user_id=user.id, connection_id=connection.id, connection_revision=connection.revision,
        operation=plan.operation, status="draft", generation_ms=elapsed_ms(started),
        plan_source=source,
        plan_secret=encrypt(settings, plan.model_dump()), prompt_secret=encrypt(settings, question),
        preview_secret=encrypt(settings, preview),
    )
    db.add(run)
    if mapping_id:
        await db.execute(update(SavedQuery).where(SavedQuery.id == mapping_id).values(hit_count=SavedQuery.hit_count + 1))
    await db.flush()
    action = {
        "model": "query.generated", "saved": "query.saved_mapping", "cache": "query.cache_hit",
        "manual": "query.manually_drafted", "edited": "query.edited",
    }[source]
    audit(db, action, user.id, connection.id, run.id)
    await db.commit()
    return view(run, settings, details=True, include_question=True)


@router.post("/connections/{connection_id}/queries")
async def generate(
    connection_id: str, data: Question, request: Request,
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    connection, roles = await connection_access(db, user, connection_id)
    if not can_read(user, roles):
        raise HTTPException(403, "Query access required")
    question = data.question.strip()
    if len(question) < 3:
        raise HTTPException(422, "Enter a question")
    await rate_limit(request, f"generation:{user.id}", 15, 60)
    settings = request.app.state.settings
    started = perf_counter()
    catalog = await draft_catalog(request, db, user, connection)
    writes_allowed = can_write_target(settings, connection) and "requester" in roles
    try:
        mapping_id, plan = await match_saved_query(db, settings, connection, catalog, question)
    except PolicyError as exc:
        return {"clarification": str(exc)}
    source = "saved"
    key = None
    if not plan:
        key, _ = await cache_address(request, db, user, connection, question, schema_signature(catalog), writes_allowed)
        plan = await cached_plan(request, key, catalog, connection.engine)
        source = "cache"
    if not plan:
        proposal = await propose_query(request, db, user, connection, catalog, question, writes_allowed)
        plan = proposal.plan
        source = "model"
        if not plan:
            return {"clarification": proposal.clarification or "Could you specify what you want to query?"}
    return await save_draft(
        request, db, user, connection, roles, catalog, plan,
        question=question, source=source, started=started, cache_key=key, mapping_id=mapping_id,
    )


@router.get("/queries/{run_id}/editor")
async def editor(run_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    run, _, _ = await load_run(db, user, run_id)
    settings = request.app.state.settings
    plan = QueryPlan.model_validate(decrypt(settings, run.plan_secret))
    return {"plan": plan.model_dump(exclude_defaults=True)}


@router.post("/connections/{connection_id}/manual-query", status_code=201)
async def manual_query(
    connection_id: str, data: ManualInput, request: Request,
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    connection, roles = await connection_access(db, user, connection_id)
    if not can_read(user, roles):
        raise HTTPException(403, "Query access required")
    parent = None
    if data.source_run_id:
        parent, _, _ = await load_run(db, user, data.source_run_id)
        if parent.connection_id != connection_id:
            raise HTTPException(404, "Query not found on this connection")
    await rate_limit(request, f"manual-query:{user.id}", 20, 60)
    started = perf_counter()
    catalog = await draft_catalog(request, db, user, connection)
    try:
        plan = data.plan if isinstance(data, PlanInput) else plan_from_sql(
            data.statement, connection.engine, connection.namespace, catalog, data.parameters,
        )
    except PolicyError as exc:
        audit(db, "query.policy_denied", user.id, connection.id)
        await db.commit()
        raise HTTPException(422, str(exc)) from exc
    settings = request.app.state.settings
    question = decrypt(settings, parent.prompt_secret) if parent else f"{plan.operation.upper()} {plan.object}"
    return await save_draft(
        request, db, user, connection, roles, catalog, plan,
        question=question, source="edited" if parent else "manual", started=started,
    )


@router.post("/queries/{run_id}/run")
async def run_read(
    run_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    run, connection, _ = await load_run(db, user, run_id)
    if run.operation != "select":
        raise HTTPException(403, "Writes require approval")
    await rate_limit(request, f"execute:{user.id}", 30, 60)
    await claim(db, run, user, "draft", "executing", "query.read_started")
    started = perf_counter()
    settings = request.app.state.settings
    try:
        connection = await locked_connection(db, connection.id, shared=True)
        if not connection:
            raise ChangedTarget("The connection was deleted")
        _, roles = await connection_access(db, user, connection.id)
        if not can_read(user, roles):
            raise ChangedTarget("Query access was revoked")
        plan, catalog = await runtime_plan(request, connection, run)
        target = open_connector(settings, connection)
        try:
            rows, truncated = await target.read(plan, catalog)
        finally:
            await target.close()
    except (ChangedTarget, HTTPException):
        await finish(db, run, user, "stale", elapsed_ms(started))
        raise HTTPException(409, "Query access, schema, or connection settings changed. Generate a new query.")
    except Exception as exc:
        await finish(db, run, user, "failed", elapsed_ms(started))
        raise HTTPException(502, "The database read failed or exceeded its limits") from exc
    await finish(db, run, user, "succeeded", elapsed_ms(started), len(rows))
    previous_key = decrypt(settings, run.preview_secret).get("cache_address")
    if previous_key:
        question = decrypt(settings, run.prompt_secret)
        key, ttl = await cache_address(
            request, db, user, connection, question, schema_signature(catalog),
            can_write_target(settings, connection) and "requester" in roles,
        )
        if key == previous_key:
            await cache_plan(request, key, ttl, plan)
    return {**view(run, settings, details=True), "rows": rows, "truncated": truncated}


@router.post("/queries/{run_id}/request-approval")
async def request_approval(
    run_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    run, connection, roles = await load_run(db, user, run_id)
    if "requester" not in roles or not can_write_target(request.app.state.settings, connection) or run.operation == "select":
        raise HTTPException(403, "Write requester access and an enabled write connection are required")
    if run.status != "draft":
        raise HTTPException(409, "This query has already been submitted")
    await rate_limit(request, f"submit:{user.id}", 15, 60)
    settings = request.app.state.settings
    try:
        connection = await locked_connection(db, connection.id, shared=True)
        if not connection:
            raise ChangedTarget("The connection was deleted")
        _, roles = await connection_access(db, user, connection.id)
        if "requester" not in roles:
            raise ChangedTarget("Write requester access was revoked")
        plan, catalog = await runtime_plan(request, connection, run)
        target = open_connector(settings, connection)
        try:
            fingerprint, before = await target.snapshot(plan, catalog)
        finally:
            await target.close()
        if plan.operation == "insert" and fingerprint is not None:
            raise ChangedTarget("A record with this primary key already exists")
        if plan.operation != "insert" and fingerprint is None:
            raise ChangedTarget("No visible record matches this primary key")
        preview = decrypt(settings, run.preview_secret)
        preview["before"] = before
        if len(encrypt(settings, preview)) > settings.result_bytes * 2:
            raise ChangedTarget("The affected record exceeds the approval preview size limit")
        await pause_for_review(request.app.state.approval, run.id)
    except PolicyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Could not prepare the write for approval") from exc
    await claim(
        db, run, user, "draft", "pending", "approval.requested",
        snapshot_secret=encrypt(settings, fingerprint), preview_secret=encrypt(settings, preview),
        expires_at=now() + timedelta(minutes=settings.approval_minutes),
    )
    await db.refresh(run)
    return view(run, settings, details=True, include_question=True)


@router.get("/approvals")
async def approvals(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await pending_reviews(db, user, request.app.state.settings)


async def pending_reviews(db, user, settings):
    granted = select(Grant.connection_id).where(Grant.user_id == user.id, Grant.role == "approver")
    entries = await db.scalars(
        select(QueryRun).join(Connection, Connection.id == QueryRun.connection_id).where(
            Connection.deleted_at.is_(None),
            QueryRun.connection_id.in_(granted), QueryRun.user_id != user.id, QueryRun.status == "pending",
            QueryRun.expires_at > now(), QueryRun.connection_revision == Connection.revision,
        ).order_by(QueryRun.created_at.desc()).limit(100)
    )
    return [view(run, settings, details=True, include_question=True) for run in entries]


@router.get("/approvals/overview")
async def approval_overview(
    request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    settings = request.app.state.settings
    incoming = await pending_reviews(db, user, settings)
    submitted_query = (
        select(QueryRun, Connection.revision).join(Connection, Connection.id == QueryRun.connection_id)
        .where(QueryRun.user_id == user.id, QueryRun.expires_at.is_not(None), Connection.deleted_at.is_(None))
    )
    if not user.is_admin:
        access = select(Grant.connection_id).where(Grant.user_id == user.id, Grant.role.in_(["reader", "requester"]))
        submitted_query = submitted_query.where(QueryRun.connection_id.in_(access))
    submitted = await db.execute(submitted_query.order_by(QueryRun.created_at.desc()).limit(100))

    reviewed = await db.scalars(
        select(QueryRun)
        .join(Grant, and_(
            Grant.connection_id == QueryRun.connection_id, Grant.user_id == user.id, Grant.role == "approver",
        ))
        .join(Connection, Connection.id == QueryRun.connection_id)
        .where(QueryRun.approver_id == user.id, QueryRun.connection_revision == Connection.revision,
               Connection.deleted_at.is_(None))
        .order_by(QueryRun.created_at.desc()).limit(100)
    )
    return {
        "incoming": incoming,
        "submitted": [
            view(run, settings, include_question=True, connection_revision=revision) for run, revision in submitted
        ],
        "reviewed": [view(run, settings, include_question=True) for run in reviewed],
    }


@router.post("/queries/{run_id}/decision")
async def decide(
    run_id: str, data: Decision, request: Request, user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
):
    if request.app.state.settings.desktop_storage:
        raise HTTPException(403, "Approval-gated writes require PostgreSQL as the desktop workspace store.")
    run, connection, roles = await load_run(db, user, run_id, review=True)
    if "approver" not in roles or run.user_id == user.id:
        raise HTTPException(403, "A different user with approver access must review this request")
    await rate_limit(request, f"approval:{user.id}", 30, 60)
    settings = request.app.state.settings
    connection = await locked_connection(db, connection.id, shared=True)
    if not connection:
        raise HTTPException(404, "Connection not found")
    _, roles = await connection_access(db, user, connection.id)
    if "approver" not in roles:
        raise HTTPException(403, "Approver access was revoked")
    approve = data.decision == "approve"
    await claim(
        db, run, user, "pending", "executing" if approve else "rejected",
        "approval.approved" if approve else "approval.rejected", approver_id=user.id,
    )
    started = perf_counter()
    attempted = False
    try:
        await record_decision(request.app.state.approval, run.id, data.decision)
        if not approve:
            await db.refresh(run)
            return view(run, settings, details=True)
        connection = await locked_connection(db, connection.id, shared=True)
        if not connection:
            raise ChangedTarget("The connection was deleted")
        _, approver_roles = await connection_access(db, user, connection.id)
        requester = await db.get(Grant, (run.user_id, connection.id, "requester"))
        if not requester or "approver" not in approver_roles or run.expires_at <= now():
            raise ChangedTarget("Approval expired or access changed")
        plan, catalog = await runtime_plan(request, connection, run)
        expected = decrypt(settings, run.snapshot_secret)
        target = open_connector(settings, connection, write=True)
        try:
            attempted = True
            affected = await target.write(plan, catalog, expected)
        finally:
            await target.close()
    except (ChangedTarget, HTTPException) as exc:
        message = str(exc) if isinstance(exc, ChangedTarget) else "The target, approval, or connection changed. Submit a fresh request."
        if approve:
            await finish(db, run, user, "stale", elapsed_ms(started), message=message)
        raise HTTPException(409, message) from exc
    except Exception as exc:
        if not approve:
            await db.refresh(run)
            return view(run, settings, details=True)
        message = "The write outcome is uncertain. Check the database and audit log." if attempted else "The approval could not be executed."
        await finish(db, run, user, "unknown" if attempted else "failed", elapsed_ms(started), message=message)
        raise HTTPException(502, message) from exc
    await finish(db, run, user, "succeeded", elapsed_ms(started), affected)
    return view(run, settings, details=True)


@router.get("/connections/{connection_id}/history")
async def history(
    connection_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    connection, _ = await connection_access(db, user, connection_id)
    entries = await db.scalars(select(QueryRun).where(
        QueryRun.connection_id == connection_id, QueryRun.user_id == user.id,
    ).order_by(QueryRun.created_at.desc()).limit(100))
    return [
        view(run, request.app.state.settings, include_question=True, connection_revision=connection.revision)
        for run in entries
    ]


@router.get("/queries/{run_id}")
async def details(
    run_id: str, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    run, connection, _ = await load_run(db, user, run_id, review=True)
    return view(
        run, request.app.state.settings, details=True, include_question=True, connection_revision=connection.revision,
    )


def p95(values):
    values = sorted(values)
    return values[(95 * len(values) + 99) // 100 - 1] if values else None


@router.get("/connections/{connection_id}/metrics")
async def metrics(
    connection_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
):
    await connection_access(db, user, connection_id)
    statement = select(QueryRun).where(QueryRun.connection_id == connection_id)
    if not user.is_admin:
        statement = statement.where(QueryRun.user_id == user.id)
    rows = list(await db.scalars(statement.order_by(QueryRun.created_at.desc()).limit(1000)))
    finished = [run for run in rows if run.execution_ms is not None]
    errors = sum(run.status != "succeeded" for run in finished)
    return {
        "generated": len(rows), "executed": len(finished), "errors": errors,
        "error_rate": errors / len(finished) if finished else None,
        "generation_p95_ms": p95([row.generation_ms for row in rows]),
        "execution_p95_ms": p95([row.execution_ms for row in finished]),
        "rows_returned": sum(row.row_count or 0 for row in finished if row.operation == "select"),
        "cache_hits": sum(row.plan_source == "cache" for row in rows),
        "saved_query_hits": sum(row.plan_source == "saved" for row in rows),
    }
