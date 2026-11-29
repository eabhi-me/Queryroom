import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Name = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")]
Column = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}(\.[A-Za-z_][A-Za-z0-9_]{0,62})?$")]
Scalar = str | int | float | bool | None
Engine = Literal["postgresql", "mysql", "mongodb"]
TlsMode = Literal["auto", "verify", "local"]
Role = Literal["reader", "requester", "approver"]
Operation = Literal["select", "insert", "update", "delete"]


class PolicyError(ValueError):
    pass


class ChangedTarget(PolicyError):
    pass


class TypedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Filter(TypedModel):
    field: Column
    op: Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "is_null"]
    value: Scalar | list[Scalar] = None

    @model_validator(mode="after")
    def validate_value(self):
        if self.op == "in":
            if not isinstance(self.value, list) or not 1 <= len(self.value) <= 50 or None in self.value:
                raise ValueError("IN requires 1 to 50 non-null scalars")
        elif self.op == "is_null":
            if self.value is not None:
                raise ValueError("IS NULL requires a null value")
        elif self.value is None or isinstance(self.value, list):
            raise ValueError("The comparison requires a non-null scalar")
        return self


class Aggregate(TypedModel):
    function: Literal["count", "sum", "avg", "min", "max"]
    field: Column | None = None
    alias: Name


class Join(TypedModel):
    object: Name
    source_field: Name
    target_field: Name


class Sort(TypedModel):
    field: Column
    direction: Literal["asc", "desc"] = "asc"


class QueryPlan(TypedModel):
    operation: Operation = "select"
    object: Name
    fields: list[Column] = Field(default_factory=list, max_length=30)
    filters: list[Filter] = Field(default_factory=list, max_length=15)
    joins: list[Join] = Field(default_factory=list, max_length=4)
    aggregates: list[Aggregate] = Field(default_factory=list, max_length=8)
    group_by: list[Column] = Field(default_factory=list, max_length=8)
    order_by: list[Sort] = Field(default_factory=list, max_length=8)
    limit: int | None = Field(default=None, ge=1, le=1000)
    values: dict[Name, Scalar] = Field(default_factory=dict, max_length=30)


class FieldInfo(TypedModel):
    type: str
    nullable: bool = True


class ObjectInfo(TypedModel):
    fields: dict[str, FieldInfo]
    primary_key: list[str] = Field(default_factory=list)
    relations: list[dict] = Field(default_factory=list)
    transactional: bool = True


Catalog = dict[str, ObjectInfo]


def valid_name(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", value))


def resolve(field: str, base: str, included: dict[str, ObjectInfo]) -> tuple[str, str, FieldInfo]:
    object_name, _, name = field.rpartition(".")
    object_name = object_name or base
    if object_name not in included or name not in included[object_name].fields:
        raise PolicyError(f"Field is outside the connection scope: {field}")
    return object_name, name, included[object_name].fields[name]


def label(field: str) -> str:
    return field.replace(".", "__")


def validate_plan(plan: QueryPlan, catalog: Catalog, engine: Engine, write_enabled: bool) -> None:
    if plan.object not in catalog:
        raise PolicyError("The requested table or collection is outside the connection scope")
    target = catalog[plan.object]
    included = {plan.object: target}
    for join in plan.joins:
        if engine == "mongodb" or join.object in included or join.object not in catalog:
            raise PolicyError("The join is outside the supported scope")
        resolve(join.source_field, plan.object, included)
        included[join.object] = catalog[join.object]
        resolve(join.target_field, join.object, included)
        if not any(
            relation["object"] == join.object and relation["source"] == join.source_field
            and relation["target"] == join.target_field for relation in target.relations
        ):
            raise PolicyError("The join requires a visible foreign-key relationship")

    for field in [*plan.fields, *plan.group_by, *(f.field for f in plan.filters)]:
        resolve(field, plan.object, included)

    if plan.operation == "select":
        if plan.values or (plan.group_by and not plan.aggregates) or (plan.aggregates and plan.fields):
            raise PolicyError("The read has an unsupported projection")
        projected = [label(field) for field in plan.group_by or plan.fields]
        for aggregate in plan.aggregates:
            if engine == "mongodb" and aggregate.alias == "_id":
                raise PolicyError("MongoDB reserves _id for the group key")
            if aggregate.field:
                resolve(aggregate.field, plan.object, included)
            elif aggregate.function != "count":
                raise PolicyError("This aggregate requires a field")
            projected.append(aggregate.alias)
        if len(projected) != len(set(projected)):
            raise PolicyError("Result names must be unique")
        if engine == "mongodb" and any("." in field for field in [
            *plan.fields, *plan.group_by, *(f.field for f in plan.filters),
            *(a.field for a in plan.aggregates if a.field), *(s.field for s in plan.order_by),
        ]):
            raise PolicyError("MongoDB supports top-level field names")
        for order in plan.order_by:
            if plan.aggregates:
                if order.field not in projected:
                    raise PolicyError("Sort aggregate results by a result name")
            else:
                resolve(order.field, plan.object, included)
        return

    if not write_enabled:
        raise PolicyError("This connection is read-only")
    if not target.transactional or len(target.primary_key) != 1:
        raise PolicyError("Writes require a supported transactional target and a single visible primary key")
    if plan.fields or plan.joins or plan.aggregates or plan.group_by or plan.order_by or plan.limit:
        raise PolicyError("Writes support one record at a time")
    key = target.primary_key[0]
    for field in plan.values:
        resolve(field, plan.object, included)
    if plan.operation == "insert":
        if plan.filters or plan.values.get(key) is None:
            raise PolicyError("An insert requires an explicit primary key and no filters")
        return
    if len(plan.filters) != 1 or plan.filters[0].field != key or plan.filters[0].op != "eq":
        raise PolicyError("Updates and deletes require one primary-key equality filter")
    if plan.operation == "update" and (not plan.values or key in plan.values):
        raise PolicyError("An update requires values and cannot change the primary key")
    if plan.operation == "delete" and plan.values:
        raise PolicyError("A delete cannot supply replacement values")
