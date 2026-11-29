from decimal import Decimal, InvalidOperation
from math import isfinite

from pydantic import ValidationError
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from app.plans import Catalog, PolicyError, QueryPlan, label, valid_name


COMPARISONS = {exp.EQ: "eq", exp.NEQ: "ne", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte"}
AGGREGATES = {exp.Count: "count", exp.Sum: "sum", exp.Avg: "avg", exp.Min: "min", exp.Max: "max"}
SUPPORTED = "Use a single SELECT, INSERT, UPDATE, or DELETE supported by the query editor."


def only_args(node, *allowed):
    if any(key not in allowed and value for key, value in node.args.items()):
        raise PolicyError("A clause or expression in this SQL is outside the supported query syntax.")


class SqlDraft:
    def __init__(self, dialect: str, namespace: str, catalog: Catalog, parameters: dict):
        self.dialect = dialect
        self.namespace = namespace
        self.catalog = catalog
        self.parameters = parameters
        self.aliases = {}
        self.base = ""

    def identifier(self, node):
        if not isinstance(node, exp.Identifier) or not valid_name(node.name):
            raise PolicyError("Use a simple table, column, or alias name.")
        if self.dialect == "postgres" and not node.quoted:
            return node.name.lower()
        return node.name

    def check_scope(self, node):
        schema = node.args.get("db")
        if schema is not None and self.identifier(schema) != self.namespace:
            raise PolicyError("Use the schema or database configured for this connection.")

    def table(self, node):
        if not isinstance(node, exp.Table):
            raise PolicyError("Use a table from the connection schema.")
        only_args(node, "this", "db", "alias")
        self.check_scope(node)
        name = self.identifier(node.this)
        alias = node.args.get("alias")
        if alias:
            only_args(alias, "this")
        reference = self.identifier(alias.this) if alias else name
        if name not in self.catalog:
            raise PolicyError("The requested table is outside the connection scope.")
        if reference in self.aliases or name in self.aliases.values():
            raise PolicyError("Each table can appear once in a query.")
        self.aliases[reference] = name
        return name

    def column(self, node):
        if not isinstance(node, exp.Column):
            raise PolicyError("Use a column name in this SQL expression.")
        only_args(node, "this", "table", "db")
        self.check_scope(node)
        name = self.identifier(node.this)
        table = node.args.get("table")
        if table:
            object_name = self.aliases.get(self.identifier(table))
            if not object_name or name not in self.catalog[object_name].fields:
                raise PolicyError("A column is outside the connection scope.")
        else:
            matches = [item for item in self.aliases.values() if name in self.catalog[item].fields]
            if len(matches) != 1:
                raise PolicyError("Qualify ambiguous columns and use fields in the connection scope.")
            object_name = matches[0]
        return object_name, name

    def field(self, node):
        object_name, name = self.column(node)
        return name if object_name == self.base else f"{object_name}.{name}"

    def value(self, node, field_type=""):
        if isinstance(node, exp.Placeholder):
            if not node.name or node.name not in self.parameters:
                raise PolicyError("Supply values for every named SQL parameter.")
            return self.parameters[node.name]
        if isinstance(node, exp.Null):
            return None
        if isinstance(node, exp.Boolean):
            return node.this
        negative = isinstance(node, exp.Neg)
        if negative:
            node = node.this
        if isinstance(node, exp.Literal):
            if node.is_string and not negative:
                return node.this
            if not node.is_string:
                number = ("-" if negative else "") + node.this
                if field_type.lower().startswith(("numeric", "decimal")):
                    return number
                if "." not in number and "e" not in number.lower():
                    return int(number)
                result = float(Decimal(number))
                if isfinite(result):
                    return result
        raise PolicyError("Use literal values or named parameters in filters and changes.")

    def filters(self, where):
        if where is None:
            return []
        if isinstance(where, (exp.Where, exp.Paren)):
            only_args(where, "this")
            return self.filters(where.this)
        if isinstance(where, exp.And):
            only_args(where, "this", "expression")
            return self.filters(where.this) + self.filters(where.expression)
        if type(where) not in {*COMPARISONS, exp.In, exp.Is}:
            raise PolicyError("Use comparisons, IN, and IS NULL joined with AND.")
        field = self.field(where.this)
        table, name = self.column(where.this)
        field_type = self.catalog[table].fields[name].type
        if isinstance(where, exp.In):
            only_args(where, "this", "expressions")
            return [{"field": field, "op": "in", "value": [self.value(value, field_type) for value in where.expressions]}]
        only_args(where, "this", "expression")
        if isinstance(where, exp.Is) and isinstance(where.expression, exp.Null):
            return [{"field": field, "op": "is_null"}]
        operator = COMPARISONS.get(type(where))
        if not operator:
            raise PolicyError("Use IS NULL for null tests.")
        return [{"field": field, "op": operator, "value": self.value(where.expression, field_type)}]

    def join(self, node):
        only_args(node, "this", "kind", "on")
        if node.kind not in {"", "INNER"} or not isinstance(node.args.get("on"), exp.EQ):
            raise PolicyError("Use an inner join with one foreign-key equality.")
        joined = self.table(node.this)
        on = node.args["on"]
        only_args(on, "this", "expression")
        left, right = self.column(on.this), self.column(on.expression)
        if right[0] == self.base:
            left, right = right, left
        if left[0] != self.base or right[0] != joined:
            raise PolicyError("A join must connect the base table directly to a joined table.")
        return {"object": joined, "source_field": left[1], "target_field": right[1]}

    def projection(self, expressions, has_joins):
        fields = []
        aggregates = []
        if len(expressions) == 1 and isinstance(expressions[0], exp.Star) and not has_joins:
            only_args(expressions[0])
            return fields, aggregates
        for expression in expressions:
            alias = None
            if isinstance(expression, exp.Alias):
                only_args(expression, "this", "alias")
                alias = self.identifier(expression.args["alias"])
                expression = expression.this
            function = AGGREGATES.get(type(expression))
            if function:
                only_args(expression, "this", *(("big_int",) if isinstance(expression, exp.Count) else ()))
                if isinstance(expression, exp.Count) and isinstance(expression.this, exp.Star):
                    only_args(expression.this)
                    field = None
                else:
                    field = self.field(expression.this)
                aggregates.append({"function": function, "field": field, "alias": alias or function})
                continue
            table, name = self.column(expression)
            field = name if table == self.base else f"{table}.{name}"
            if table == self.base and alias == label(f"{table}.{name}"):
                field = f"{table}.{name}"
            if alias and alias != label(field):
                raise PolicyError("Column aliases must match the field name. Aggregate aliases can be custom.")
            fields.append(field)
        return fields, aggregates

    def sort(self, order, aggregates, groups):
        if order is None:
            return []
        only_args(order, "expressions")
        fields = {label(field): field for field in groups}
        names = {entry["alias"] for entry in aggregates} | fields.keys()
        result = []
        for item in order.expressions:
            if not isinstance(item, exp.Ordered):
                raise PolicyError("Sort by a column or aggregate alias.")
            only_args(item, "this", "desc", "nulls_first")
            descending = bool(item.args.get("desc"))
            expected_nulls = descending if self.dialect == "postgres" else not descending
            if item.args.get("nulls_first") != expected_nulls:
                raise PolicyError("Use the database's default null ordering.")
            expression = item.this
            simple = expression.args.get("this") if isinstance(expression, exp.Column) and not expression.table else None
            alias = self.identifier(simple) if simple is not None else None
            if alias in names:
                only_args(expression, "this")
                field = alias if aggregates else fields[alias]
            else:
                field = self.field(expression)
                if aggregates:
                    field = next((label(group) for group in groups if group.removeprefix(self.base + ".") == field), field)
            result.append({"field": field, "direction": "desc" if descending else "asc"})
        return result

    def select(self, statement):
        only_args(statement, "from_", "joins", "expressions", "where", "group", "order", "limit")
        source = statement.args.get("from_")
        if not source:
            raise PolicyError("Select from a table in the connection schema.")
        only_args(source, "this")
        self.base = self.table(source.this)
        joins = [self.join(join) for join in statement.args.get("joins", [])]
        fields, aggregates = self.projection(statement.expressions, bool(joins))
        group = statement.args.get("group")
        if group:
            only_args(group, "expressions")
        group_fields = [self.field(item) for item in group.expressions] if group else []
        if aggregates and sorted(item.removeprefix(self.base + ".") for item in fields) != sorted(group_fields):
            raise PolicyError("Select the grouped columns together with the aggregates.")
        if group and not aggregates:
            raise PolicyError("Grouping requires an aggregate.")
        limit = statement.args.get("limit")
        if limit:
            only_args(limit, "expression")
        return {
            "object": self.base, "joins": joins, "fields": [] if aggregates else fields,
            "filters": self.filters(statement.args.get("where")), "aggregates": aggregates,
            "group_by": fields if aggregates else [], "order_by": self.sort(statement.args.get("order"), aggregates, fields),
            "limit": self.value(limit.expression) if limit else None,
        }

    def write(self, statement):
        operation = statement.key
        returning = statement.args.get("returning")
        values = {}
        if operation == "insert":
            only_args(statement, "this", "expression", "returning")
            source, rows = statement.this, statement.expression
            if not isinstance(source, exp.Schema) or not isinstance(rows, exp.Values):
                raise PolicyError("Insert one record using a column list and VALUES.")
            only_args(source, "this", "expressions")
            only_args(rows, "expressions")
            self.base = self.table(source.this)
            columns = [self.identifier(item) for item in source.expressions]
            if len(rows.expressions) != 1 or not isinstance(rows.expressions[0], exp.Tuple) or len(columns) != len(rows.expressions[0].expressions):
                raise PolicyError("Insert exactly one row with a value for each listed column.")
            if len(columns) != len(set(columns)):
                raise PolicyError("List each insert column once.")
            fields = self.catalog[self.base].fields
            if not set(columns) <= fields.keys():
                raise PolicyError("An insert column is outside the connection scope.")
            values = {key: self.value(value, fields[key].type) for key, value in zip(columns, rows.expressions[0].expressions)}
        else:
            allowed = ("expressions",) if operation == "update" else ()
            only_args(statement, "this", "where", "returning", *allowed)
            self.base = self.table(statement.this)
            for assignment in statement.expressions:
                if not isinstance(assignment, exp.EQ):
                    raise PolicyError("Assign a literal or named parameter to each changed column.")
                only_args(assignment, "this", "expression")
                field = self.field(assignment.this)
                if field in values:
                    raise PolicyError("Set each column once.")
                values[field] = self.value(assignment.expression, self.catalog[self.base].fields[field].type)
        if returning:
            only_args(returning, "expressions")
            if self.dialect != "postgres" or [self.field(item) for item in returning.expressions] != self.catalog[self.base].primary_key:
                raise PolicyError("The PostgreSQL write preview can only return the primary key.")
        return {"operation": operation, "object": self.base, "values": values,
                "filters": self.filters(statement.args.get("where"))}


def plan_from_sql(statement, engine, namespace, catalog, parameters):
    if engine not in {"postgresql", "mysql"}:
        raise PolicyError("Use the JSON query plan editor for MongoDB.")
    dialect = "postgres" if engine == "postgresql" else "mysql"
    try:
        statements = [item for item in parse(statement, read=dialect) if item is not None]
    except (SqlglotError, RecursionError) as exc:
        raise PolicyError("Could not parse the SQL. Check the statement syntax.") from exc
    if len(statements) != 1:
        raise PolicyError(SUPPORTED)
    query = statements[0]
    parser = SqlDraft(dialect, namespace, catalog, parameters)
    try:
        if isinstance(query, exp.Select):
            return QueryPlan.model_validate(parser.select(query))
        if isinstance(query, (exp.Insert, exp.Update, exp.Delete)):
            return QueryPlan.model_validate(parser.write(query))
    except (ValidationError, InvalidOperation, OverflowError, RecursionError) as exc:
        raise PolicyError("The SQL values or query shape are outside the supported query syntax.") from exc
    raise PolicyError(SUPPORTED)
