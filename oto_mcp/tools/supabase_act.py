"""Supabase — the ROW writes, in one tool: `supabase_act` (14/12/2026).

`tools/supabase.py` only reads (projects, auth config, logs) and stays that way: the
writes live in their OWN tool, because an MCP client authorizes TOOLS, not ops (`ACTE`,
convention `<ns>_act` of 17/10/2026, same shape as `silae_act`).

Same credential as the reads — the Management API PAT (`sbp_…`) — and one endpoint,
`POST /v1/projects/{ref}/database/query` (`oto.tools.supabase.run_query`). It runs as the
project's privileged role: Row Level Security does NOT apply. No PostgREST: it would need
a second credential (the project's service key).

Decided 15/12/2026: the tool writes ROWS, never the structure or the rights of the
database, and it takes NO SQL from its caller. Free SQL writes are not offered: the
official Supabase MCP server is the tool for deeper work. Every statement is built here:

- `insert_rows` / `upsert_rows`: rows into a table; `upsert_rows` names its conflict
  columns (`on_conflict`), the other given columns are updated.
- `update_rows`: `values` on the rows `where` selects.
- `delete_rows`: the rows `where` selects.

`where` is a structured filter, required and non-empty for update and delete: a list of
`{column, op, value}`, ANDed, `op` from a closed list (`FILTER_OPS`).

What the construction guarantees:
- an identifier (schema, table, column) matches `_IDENT` — letters, digits, underscore —
  and is sent between double quotes: never spliced raw, never a keyword or an expression;
- a value never enters the SQL text: the values travel as JSON parameters, read through
  `pg_catalog.json_populate_record(set)` typed by the table's own row type, so Postgres
  casts each one to its column's type;
- every function called is `pg_catalog`'s, named with its schema; a column is always
  written unqualified (`"col"`, never `t."col"`), so Postgres never reads it as a call;
- the table is in `public` or in a schema the connection opens; Supabase's and Postgres's
  own schemas never open (`RESERVED_SCHEMAS`);
- the project is one the connection lists as open to writes — none listed, none open,
  since a Management API token reaches every project of its owner.
What it does not change: the comparison operators are Postgres's for the column's type
(an extension's type brings its own); the database's own triggers, defaults, rules and
views run as they are defined — the org's objects, which this tool cannot create.

⚠️ Gates, in order: the org's access level (`providers/supabase.ACCESS_LEVELS`): `read` —
the DEFAULT, so every PAT installed while Supabase was read-only keeps reading — serves
none of these ops; an org admin sets `full`. Then the connection's reach (non-secret
fields, `providers/supabase.py`): the projects and the schemas open to writes. Then the
MCP client's confirmation (`ACTE`).

`dry_run=True` runs every check and returns the SQL it WOULD run without running it; for
`update_rows` / `delete_rows` it also counts, read-only, the rows `where` selects today.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal, Optional

from fastmcp import FastMCP
from mcp.types import INVALID_PARAMS, ErrorData

from .. import access
from ..mcp_errors import McpError
from .lecture import ACTE

_OPS = ("insert_rows", "upsert_rows", "update_rows", "delete_rows")

#: op → the arguments it uses besides `op`, `project_ref`, `dry_run`.
_USES: dict[str, tuple[str, ...]] = {
    "insert_rows": ("table", "schema", "rows"),
    "upsert_rows": ("table", "schema", "rows", "on_conflict"),
    "update_rows": ("table", "schema", "values", "where"),
    "delete_rows": ("table", "schema", "where"),
}

#: Rows one insert/upsert call sends at most — the platform's batch cap
#: (`effets.LOT_MAX`, declared in `effets.LOTS`).
MAX_ROWS = 50
#: Rows echoed back in the answer at most; `count` always says how many there were.
MAX_RETURNED = 50
#: Characters of a Supabase error body kept in the message, JSON or text alike.
MAX_ERROR_CHARS = 800
#: Values one `in` condition lists at most.
MAX_IN_VALUES = 500

#: The connection's non-secret fields (`providers/supabase.py`, kept in `meta`).
PROJECTS_FIELD = "projects"
SCHEMAS_FIELD = "schemas"

#: Always open.
PUBLIC = "public"
#: Never open, even when a connection lists them: the schemas Supabase runs its own
#: services in, and Postgres's (every `pg_*` schema too, see `_open_schemas`).
RESERVED_SCHEMAS = frozenset({
    "auth", "storage", "realtime", "_realtime", "extensions", "graphql", "graphql_public",
    "net", "pgbouncer", "pgsodium", "pgsodium_masks", "vault", "supabase_functions",
    "supabase_migrations", "_analytics", "_supavisor", "cron", "pgmq", "pgtle",
    "information_schema",
})

#: The filter operators: comparisons, `in` (a list of values), and the two null tests.
FILTER_OPS = ("=", "<>", "<", "<=", ">", ">=", "in", "is null", "is not null")
_COMPARISONS = frozenset({"=", "<>", "<", "<=", ">", ">="})

#: A schema, table or column name this tool writes: letters, digits, underscore.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_SEP = re.compile(r"[\s,;]+")


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _ident(name: Any, what: str) -> str:
    """A Postgres identifier, checked against `_IDENT` then double-quoted."""
    if not isinstance(name, str) or not _IDENT.fullmatch(name):
        raise _bad(f"{what} must be a name of letters, digits and underscores "
                   f"(at most 63, not starting with a digit), got {name!r}")
    return f'"{name}"'


def _names(value: Any) -> list[str]:
    """A connection setting listing names: commas, semicolons or blanks between them."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else _SEP.split(str(value))
    return [s for s in (str(i).strip() for i in items) if s]


def _open_schemas(config: dict) -> frozenset[str]:
    """`public` and the schemas the connection opens. A reserved schema listed there is
    refused, never dropped: the connection says something the tool will not do."""
    extra = set(_names(config.get(SCHEMAS_FIELD)))
    reserved = sorted(s for s in extra if s in RESERVED_SCHEMAS or s.startswith("pg_"))
    if reserved:
        raise _bad(f"the Supabase connection opens {', '.join(reserved)}: Supabase's and "
                   "Postgres's own schemas cannot be opened — an org admin removes them "
                   "from the connection")
    return frozenset({PUBLIC} | extra)


def _project_open(project_ref: str, config: dict) -> None:
    """The project is one the connection lists — none listed, none open."""
    listed = _names(config.get(PROJECTS_FIELD))
    if not listed:
        raise _bad("no Supabase project is open to writes: an org admin lists the project "
                   "refs this tool may write to in the Supabase connection (field "
                   "'Projects open to writes')")
    if project_ref not in listed:
        raise _bad(f"project {project_ref} is not open to writes (open: {', '.join(listed)}); "
                   "an org admin adds it in the Supabase connection")


def _table(schema: Optional[str], table: Optional[str], open_schemas: frozenset[str]) -> str:
    """`"schema"."table"`, the schema one the connection opens (`public` by default)."""
    name = PUBLIC if schema is None else schema
    quoted = _ident(name, "schema")
    if name not in open_schemas:
        raise _bad(f"schema {name!r} is not open to this tool (open: "
                   f"{', '.join(sorted(open_schemas))}); an org admin opens a schema of its "
                   "own in the Supabase connection")
    return f"{quoted}.{_ident(table, 'table')}"


def _columns(d: Any, what: str) -> list[str]:
    if not isinstance(d, dict) or not d:
        raise _bad(f"{what} must be a non-empty object {{column: value}}")
    return list(d)


def _record(t: str, n: int) -> str:
    """The row `$n` (a JSON object) typed by the table's row type."""
    return f"pg_catalog.json_populate_record(NULL::{t}, ${n}::json)"


def _where(t: str, where: Any, first: int) -> tuple[str, list[str]]:
    """The structured filter → `(SQL condition, parameters from $first on)`.

    Each condition compares the UNQUALIFIED column of the table written to a value read,
    in a subquery, from its own JSON parameter typed by the row type: `"c" = (SELECT "c"
    FROM pg_catalog.json_populate_record(NULL::t, $k::json))`. Inside the subquery the
    name is the parameter row's column; outside it, the table's."""
    if not isinstance(where, list) or not where:
        raise _bad("where must be a non-empty list of {column, op, value} — a write never "
                   "reaches a whole table")
    parts: list[str] = []
    params: list[str] = []
    for i, cond in enumerate(where):
        if not isinstance(cond, dict) or not set(cond) <= {"column", "op", "value"}:
            raise _bad(f"where[{i}] must be an object {{column, op, value}}")
        c = _ident(cond.get("column"), f"where[{i}].column")
        op = cond.get("op")
        op = " ".join(op.lower().split()) if isinstance(op, str) else op
        if op not in FILTER_OPS:
            raise _bad(f"where[{i}].op must be one of {', '.join(FILTER_OPS)}, got {op!r}")
        value = cond.get("value")
        if op in ("is null", "is not null"):
            if value is not None:
                raise _bad(f"where[{i}]: '{op}' takes no value")
            parts.append(f"({c} {op.upper()})")
            continue
        n = first + len(params)
        if op == "in":
            if (not isinstance(value, list) or not value or len(value) > MAX_IN_VALUES
                    or any(v is None for v in value)):
                raise _bad(f"where[{i}]: 'in' takes a non-empty list of at most "
                           f"{MAX_IN_VALUES} values, none null")
            params.append(json.dumps([{cond["column"]: v} for v in value], default=str))
            parts.append(f"({c} IN (SELECT {c} FROM "
                         f"pg_catalog.json_populate_recordset(NULL::{t}, ${n}::json)))")
        else:
            if value is None:
                raise _bad(f"where[{i}]: '{op}' takes a value — 'is null' tests a null")
            params.append(json.dumps({cond["column"]: value}, default=str))
            parts.append(f"({c} {op} (SELECT {c} FROM {_record(t, n)}))")
    return " AND ".join(parts), params


# --- the table ops, as one parameterised statement each -------------------------

def _insert_sql(t: str, rows: list[dict], on_conflict: Optional[list[str]]) -> str:
    cols: list[str] = []
    for r in rows:
        for k in _columns(r, "each row"):
            if k not in cols:
                cols.append(k)
    q = ", ".join(_ident(c, "column") for c in cols)
    sql = (f"INSERT INTO {t} ({q}) SELECT {q} "
           f"FROM pg_catalog.json_populate_recordset(NULL::{t}, $1::json)")
    if on_conflict is not None:
        keys = [_ident(c, "on_conflict column") for c in on_conflict]
        rest = [c for c in cols if c not in on_conflict]
        if rest:
            # EXCLUDED."c": `c` is in the column list of the INSERT, so a real column.
            sets = ", ".join(f"{_ident(c, 'column')} = EXCLUDED.{_ident(c, 'column')}"
                             for c in rest)
            sql += f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {sets}"
        else:
            sql += f" ON CONFLICT ({', '.join(keys)}) DO NOTHING"
    return sql + " RETURNING *"


def _update_sql(t: str, values: dict, condition: str) -> str:
    cols = ", ".join(_ident(c, "column") for c in values)
    return (f"UPDATE {t} SET ({cols}) = (SELECT {cols} FROM {_record(t, 1)}) "
            f"WHERE {condition} RETURNING *")


def _delete_sql(t: str, condition: str) -> str:
    return f"DELETE FROM {t} WHERE {condition} RETURNING *"


def _count_sql(t: str, condition: str) -> str:
    return f"SELECT pg_catalog.count(*)::int AS n FROM {t} WHERE {condition}"


def _answer(op: str, rows: list) -> dict:
    out: dict = {"op": op, "count": len(rows), "rows": rows[:MAX_RETURNED]}
    if len(rows) > MAX_RETURNED:
        out["rows_truncated"] = True
    return out


def register(mcp: FastMCP) -> None:
    from oto.tools.supabase import client as sb

    def _run(token: str, project_ref: str, query: str, parameters: list,
             read_only: bool = False) -> list:
        from oto.tools.common.errors import UpstreamHTTPError

        try:
            return sb.run_query(project_ref, query, parameters=parameters,
                                read_only=read_only, token=token)
        except UpstreamHTTPError as e:
            body = e.body if isinstance(e.body, str) else json.dumps(e.body, default=str)
            raise _bad(f"Supabase {e.status_code}: {body[:MAX_ERROR_CHARS]}") from None

    @mcp.tool(annotations=ACTE)
    def supabase_act(
        op: Literal["insert_rows", "upsert_rows", "update_rows", "delete_rows"],
        project_ref: str,
        table: str,
        schema: Optional[str] = None,
        rows: Optional[list[dict]] = None,
        on_conflict: Optional[list[str]] = None,
        values: Optional[dict] = None,
        where: Optional[list[dict]] = None,
        dry_run: bool = False,
    ) -> Any:
        """⚠️ WRITES rows into a table of a Supabase project's Postgres database, as its
        privileged role (Row Level Security does NOT apply). Rows only, through the four
        ops below: the tool builds the SQL itself and takes none — free SQL writes are not
        offered; for anything beyond rows (schema changes, migrations, SQL of your own),
        use the official Supabase MCP server. Reading the projects is
        `supabase_list_projects`; prepare with dry_run=true and show it first.

        Reach, set in the org's Supabase connection: only the projects it lists as open to
        writes (none listed = none open), and only the `public` schema plus the schemas it
        opens (Supabase's own schemas — auth, storage… — never). Schema, table and column
        names are letters, digits and underscores.

        `op`:
        - "insert_rows" (`rows`): inserts up to 50 rows `[{column: value}]`. A column
          given in one row and absent from another gets NULL there (not its default):
          send rows with the same keys.
        - "upsert_rows" (`rows`, `on_conflict`): inserts, or on a conflict on the
          `on_conflict` columns (a unique key or the primary key) updates the other given
          columns.
        - "update_rows" (`values`, `where`): sets `values` {column: value} on every row
          `where` selects.
        - "delete_rows" (`where`): deletes the rows `where` selects.

        `where` (required, non-empty for update_rows and delete_rows): a list of
        conditions, all of which must hold — `{"column": "id", "op": "=", "value": 42}`.
        `op` is one of =, <>, <, <=, >, >=, in (value: a list), is null, is not null (no
        value).

        Answer: `count` (rows written) and up to 50 of them (`rows`). dry_run=true returns
        the SQL and parameters it would run without running them; for
        update_rows/delete_rows it also counts, read-only, how many rows `where` selects
        now (`would_affect`).

        The org's access level must be `full`: at `read` (the default) this tool is not
        served.

        Args:
            op: the write to make.
            project_ref: the project ref (20 lowercase letters), from
                supabase_list_projects; one the connection opens to writes.
            table: table name.
            schema: schema name, default "public"; another one must be open.
            rows: insert_rows / upsert_rows — the rows, [{column: value}].
            on_conflict: upsert_rows — the conflict columns, e.g. ["id"] or ["email"].
            values: update_rows — {column: new value}.
            where: update_rows / delete_rows — [{column, op, value}], all ANDed.
            dry_run: check everything and return the SQL, without writing.
        """
        if op not in _OPS:
            raise _bad(f"op must be one of {', '.join(_OPS)}")
        if not isinstance(project_ref, str) or not re.fullmatch(r"[a-z0-9]{8,40}", project_ref):
            raise _bad("project_ref must be a project ref (lowercase letters and digits), "
                       "see supabase_list_projects")
        provided = {"schema": schema, "rows": rows, "on_conflict": on_conflict,
                    "values": values, "where": where}
        for name, v in provided.items():
            if name not in _USES[op] and v is not None:
                raise _bad(f"op='{op}' does not use {name}")

        rc = access.resolve_credential("supabase", want="auto")
        config = rc.config or {}
        _project_open(project_ref, config)
        t = _table(schema, table, _open_schemas(config))

        count: Optional[tuple[str, list[str]]] = None
        if op in ("insert_rows", "upsert_rows"):
            if not isinstance(rows, list) or not rows:
                raise _bad(f"op='{op}' needs rows, a non-empty list of {{column: value}}")
            if len(rows) > MAX_ROWS:
                raise _bad(f"op='{op}': {MAX_ROWS} rows per call at most")
            if op == "upsert_rows":
                if not on_conflict:
                    raise _bad("op='upsert_rows' needs on_conflict (the unique columns)")
                missing = [c for c in on_conflict if any(c not in r for r in rows)]
                if missing:
                    raise _bad(f"op='upsert_rows': every row must carry {missing}")
            sql = _insert_sql(t, rows, on_conflict if op == "upsert_rows" else None)
            params = [json.dumps(rows, default=str)]
        elif op == "update_rows":
            _columns(values, "values")
            condition, wparams = _where(t, where, first=2)
            sql = _update_sql(t, values, condition)
            params = [json.dumps(values, default=str), *wparams]
            count = _count_sql(t, _where(t, where, first=1)[0]), wparams
        else:
            condition, wparams = _where(t, where, first=1)
            sql, params = _delete_sql(t, condition), wparams
            count = _count_sql(t, condition), wparams

        if dry_run:
            out: dict = {"dry_run": True, "op": op, "project_ref": project_ref,
                         "query": sql, "parameters": params}
            if count is not None:
                n = _run(rc.key, project_ref, count[0], count[1], read_only=True)
                out["would_affect"] = (n[0] or {}).get("n") if n else 0
            return out
        return _answer(op, _run(rc.key, project_ref, sql, params))
