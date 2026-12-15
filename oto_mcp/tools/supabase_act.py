"""Supabase — the ROW writes, in one tool: `supabase_act` (14/12/2026).

`tools/supabase.py` only reads (projects, auth config, logs) and stays that way: the
writes live in their OWN tool, because an MCP client authorizes TOOLS, not ops (`ACTE`,
convention `<ns>_act` of 17/10/2026, same shape as `silae_act`).

Same credential as the reads — the Management API PAT (`sbp_…`) — and one endpoint,
`POST /v1/projects/{ref}/database/query` (`oto.tools.supabase.run_query`). It runs as the
project's privileged role: Row Level Security does NOT apply. No PostgREST: it would need
a second credential (the project's service key).

Decided 15/12/2026: the tool writes ROWS, never the structure or the rights of the
database. Every statement it sends — the one `execute_sql` receives and the ones the
table ops build — goes through `_supabase_sql.check`, which judges Postgres's own parse
tree: one SELECT, INSERT, UPDATE or DELETE, no write hidden in a CTE, no SELECT INTO,
UPDATE/DELETE with a WHERE, tables in an open schema, functions from a list of usual
side-effect-free ones, sent qualified by `pg_catalog`. What it guarantees and what it
does not is written there. The one check it leaves to the database — no function named
like a `table.column` of the statement — is made here, read-only, before the run.

- `insert_rows` / `upsert_rows`: rows into a table; `upsert_rows` names its conflict
  columns (`on_conflict`), the other given columns are updated.
- `update_rows`: `values` on the rows equal to `match` (required, non-empty).
- `delete_rows`: the rows equal to `match` (required, non-empty) — never a whole table.
- `execute_sql`: ONE statement on rows, values bound by `parameters` ($1, $2…).

The table ops never splice a value into the SQL: the identifiers are quoted, the values
travel as ONE JSON parameter read through `json_populate_record(set)` typed by the table's
own row type, so Postgres casts each value to its column's type.

⚠️ Gates, in order: the org's access level (`providers/supabase.ACCESS_LEVELS`): `read` —
the DEFAULT, so every PAT installed while Supabase was read-only keeps reading — serves
none of these ops; an org admin sets `full`. Then the connection's own reach, set by
whoever sets the PAT (non-secret fields, `providers/supabase.py`): the PROJECTS open to
writes — none listed, none open, since a Management API token reaches every project of
its owner — and the schemas open besides `public`, Supabase's own never among them. Then
the MCP client's confirmation (`ACTE`).

`dry_run=True` runs every check and returns the SQL it WOULD run without running it; for
`update_rows` / `delete_rows` it also counts, read-only, the rows `match` selects today.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal, Optional

from fastmcp import FastMCP
from mcp.types import INVALID_PARAMS, ErrorData

from .. import access
from ..mcp_errors import McpError
from . import _supabase_sql as policy
from .lecture import ACTE

_OPS = ("insert_rows", "upsert_rows", "update_rows", "delete_rows", "execute_sql")

#: op → the arguments it uses besides `op`, `project_ref`, `dry_run`.
_USES: dict[str, tuple[str, ...]] = {
    "insert_rows": ("table", "schema", "rows"),
    "upsert_rows": ("table", "schema", "rows", "on_conflict"),
    "update_rows": ("table", "schema", "values", "match"),
    "delete_rows": ("table", "schema", "match"),
    "execute_sql": ("query", "parameters"),
}

#: Rows one insert/upsert call sends at most — the platform's batch cap
#: (`effets.LOT_MAX`, declared in `effets.LOTS`).
MAX_ROWS = 50
#: Rows echoed back in the answer at most; `count` always says how many there were.
MAX_RETURNED = 50
#: Characters of a Supabase error body kept in the message, JSON or text alike.
MAX_ERROR_CHARS = 800

#: The connection's non-secret fields (`providers/supabase.py`, kept in `meta`).
PROJECTS_FIELD = "projects"
SCHEMAS_FIELD = "schemas"


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _ident(name: Optional[str], what: str) -> str:
    """A Postgres identifier, quoted (`"` doubled): never spliced raw."""
    if not isinstance(name, str) or not name.strip():
        raise _bad(f"{what} must be a non-empty name")
    if "\x00" in name:
        raise _bad(f"{what} contains a NUL byte")
    return '"' + name.replace('"', '""') + '"'


def _table(schema: Optional[str], table: Optional[str], open_schemas: frozenset[str]) -> str:
    """`"schema"."table"`, the schema one the connection opens (`public` by default)."""
    name = policy.PUBLIC if schema is None else schema
    if name not in open_schemas:
        raise _bad(f"schema {name!r} is not open to this tool (open: "
                   f"{', '.join(sorted(open_schemas))}); an org admin opens a schema of its "
                   "own in the Supabase connection")
    return f"{_ident(name, 'schema')}.{_ident(table, 'table')}"


def _project_open(project_ref: str, config: dict) -> None:
    """The project is one the connection lists — none listed, none open."""
    listed = policy.names(config.get(PROJECTS_FIELD))
    if not listed:
        raise _bad("no Supabase project is open to writes: an org admin lists the project "
                   "refs this tool may write to in the Supabase connection (field "
                   "'Projects open to writes')")
    if project_ref not in listed:
        raise _bad(f"project {project_ref} is not open to writes (open: {', '.join(listed)}); "
                   "an org admin adds it in the Supabase connection")


def _checked(sql: str, open_schemas: frozenset[str], what: str) -> policy.Checked:
    try:
        return policy.check(sql, open_schemas)
    except policy.Refused as e:
        raise _bad(f"{what}: {e}") from None


def _columns(d: dict, what: str) -> list[str]:
    if not isinstance(d, dict) or not d:
        raise _bad(f"{what} must be a non-empty object {{column: value}}")
    return list(d)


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
            sets = ", ".join(f"{_ident(c, 'column')} = EXCLUDED.{_ident(c, 'column')}"
                             for c in rest)
            sql += f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {sets}"
        else:
            sql += f" ON CONFLICT ({', '.join(keys)}) DO NOTHING"
    return sql + " RETURNING *"


def _where(match: dict, alias: str) -> str:
    """`col = m.col` per key, `col IS NULL` for a null value (`=` never matches NULL)."""
    parts = []
    for k, v in match.items():
        c = _ident(k, "match column")
        parts.append(f"_t.{c} IS NULL" if v is None else f"_t.{c} = {alias}.{c}")
    return " AND ".join(parts)


def _update_sql(t: str, values: dict, match: dict) -> str:
    sets = ", ".join(f"{_ident(c, 'column')} = _v.{_ident(c, 'column')}" for c in values)
    return (f"UPDATE {t} AS _t SET {sets} "
            f"FROM pg_catalog.json_populate_record(NULL::{t}, $1::json) AS _v, "
            f"pg_catalog.json_populate_record(NULL::{t}, $2::json) AS _m "
            f"WHERE {_where(match, '_m')} RETURNING _t.*")


def _delete_sql(t: str, match: dict) -> str:
    return (f"DELETE FROM {t} AS _t "
            f"USING pg_catalog.json_populate_record(NULL::{t}, $1::json) AS _m "
            f"WHERE {_where(match, '_m')} RETURNING _t.*")


def _count_sql(t: str, match: dict) -> str:
    return (f"SELECT pg_catalog.count(*)::int AS n FROM {t} AS _t, "
            f"pg_catalog.json_populate_record(NULL::{t}, $1::json) AS _m "
            f"WHERE {_where(match, '_m')}")


def _answer(op: str, rows: list) -> dict:
    out: dict = {"op": op, "count": len(rows), "rows": rows[:MAX_RETURNED]}
    if len(rows) > MAX_RETURNED:
        out["rows_truncated"] = True
    return out


def register(mcp: FastMCP) -> None:
    from oto.tools.supabase import client as sb

    def _run(token: str, project_ref: str, query: str, parameters: Optional[list],
             read_only: bool = False) -> list:
        from oto.tools.common.errors import UpstreamHTTPError

        try:
            return sb.run_query(project_ref, query, parameters=parameters,
                                read_only=read_only, token=token)
        except UpstreamHTTPError as e:
            body = e.body if isinstance(e.body, str) else json.dumps(e.body, default=str)
            raise _bad(f"Supabase {e.status_code}: {body[:MAX_ERROR_CHARS]}") from None

    def _no_function_named(token: str, project_ref: str, attributes: frozenset[str]) -> None:
        """`t.x` is a CALL `x(t)` when `t` has no column `x`: none of the attribute names
        may be a function outside `pg_catalog` in this database (`_supabase_sql`)."""
        if not attributes:
            return
        found = _run(token, project_ref, policy.FUNCTION_NAMES_SQL,
                     [json.dumps(sorted(attributes))], read_only=True)
        clash = sorted({str(r.get("name")) for r in found if r and r.get("name")})
        if clash:
            raise _bad(f"{', '.join(clash)}: also the name of a function in this database, "
                       "so Postgres could read table.name as a call to it — refer to the "
                       "column without its table prefix")

    @mcp.tool(annotations=ACTE)
    def supabase_act(
        op: Literal["insert_rows", "upsert_rows", "update_rows", "delete_rows", "execute_sql"],
        project_ref: str,
        table: Optional[str] = None,
        schema: Optional[str] = None,
        rows: Optional[list[dict]] = None,
        on_conflict: Optional[list[str]] = None,
        values: Optional[dict] = None,
        match: Optional[dict] = None,
        query: Optional[str] = None,
        parameters: Optional[list] = None,
        dry_run: bool = False,
    ) -> Any:
        """⚠️ WRITES rows into a Supabase project's Postgres database, as its privileged
        role (Row Level Security does NOT apply). Rows only: the structure and the rights
        of the database (tables, columns, indexes, roles, grants, settings) stay out of
        reach. Reading the projects is `supabase_list_projects`; prepare with
        dry_run=true and show it first.

        Reach, set in the org's Supabase connection: only the projects it lists as open to
        writes (none listed = none open), and only the `public` schema plus the schemas it
        opens (Supabase's own schemas — auth, storage… — never).

        `op`:
        - "insert_rows" (`table`, `rows`; optional `schema`, default "public"): inserts
          up to 50 rows `[{column: value}]`. A column given in one row and absent from
          another gets NULL there (not its default): send rows with the same keys.
        - "upsert_rows" (`table`, `rows`, `on_conflict`): inserts, or on a conflict on the
          `on_conflict` columns (a unique key or the primary key) updates the other given
          columns.
        - "update_rows" (`table`, `values`, `match`): sets `values` {column: value} on
          every row whose columns equal `match` {column: value} (null = IS NULL).
          `match` is required and non-empty.
        - "delete_rows" (`table`, `match`): deletes the rows equal to `match` (required,
          non-empty — never a whole table).
        - "execute_sql" (`query`; optional `parameters` bound to $1, $2…): ONE SELECT,
          INSERT, UPDATE or DELETE, read by Postgres's own parser. Tables are qualified
          by their schema (public.leads). Refused: any other statement (CREATE, ALTER,
          DROP, TRUNCATE, GRANT, roles, settings, COPY…), a CTE that writes, SELECT INTO,
          row locks (FOR UPDATE), ORDER BY … USING, UPDATE or DELETE without WHERE
          (WHERE true means every row), a schema not open, a function outside the usual
          side-effect-free ones (text, numbers, dates, JSON, arrays, aggregates), a
          table.column whose column name is also a function of the database. Functions
          and types are sent qualified by pg_catalog (a cast to an extension's type
          fails). Put values in `parameters`, never in the query text.

        Answer: `count` (rows written / returned) and up to 50 of them (`rows`).
        dry_run=true returns the SQL and parameters it would run without running them;
        for update_rows/delete_rows it also counts, read-only, how many rows `match`
        selects now (`would_affect`).

        The org's access level must be `full`: at `read` (the default) this tool is not
        served.

        Args:
            op: the write to make.
            project_ref: the project ref (20 lowercase letters), from
                supabase_list_projects; one the connection opens to writes.
            table: table name (table ops).
            schema: schema name, default "public"; another one must be open.
            rows: insert_rows / upsert_rows — the rows, [{column: value}].
            on_conflict: upsert_rows — the conflict columns, e.g. ["id"] or ["email"].
            values: update_rows — {column: new value}.
            match: update_rows / delete_rows — {column: value} every targeted row equals.
            query: execute_sql — one SELECT, INSERT, UPDATE or DELETE.
            parameters: execute_sql — values bound to $1, $2… in query.
            dry_run: check everything and return the SQL, without writing.
        """
        if op not in _OPS:
            raise _bad(f"op must be one of {', '.join(_OPS)}")
        if not isinstance(project_ref, str) or not re.fullmatch(r"[a-z0-9]{8,40}", project_ref):
            raise _bad("project_ref must be a project ref (lowercase letters and digits), "
                       "see supabase_list_projects")
        provided = {"table": table, "schema": schema, "rows": rows, "on_conflict": on_conflict,
                    "values": values, "match": match, "query": query,
                    "parameters": parameters}
        for name, v in provided.items():
            if name not in _USES[op] and v is not None:
                raise _bad(f"op='{op}' does not use {name}")

        rc = access.resolve_credential("supabase", want="auto")
        config = rc.config or {}
        _project_open(project_ref, config)
        try:
            open_schemas = policy.schemas_open(config.get(SCHEMAS_FIELD))
        except policy.Refused as e:
            raise _bad(str(e)) from None

        count_sql: Optional[policy.Checked] = None
        if op == "execute_sql":
            if not isinstance(query, str) or not query.strip():
                raise _bad("op='execute_sql' needs query")
            checked, params = _checked(query, open_schemas, "execute_sql"), parameters
        else:
            t = _table(schema, table, open_schemas)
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
            else:
                _columns(match, "match")
                if op == "update_rows":
                    _columns(values, "values")
                    sql = _update_sql(t, values, match)
                    params = [json.dumps(values, default=str), json.dumps(match, default=str)]
                else:
                    sql = _delete_sql(t, match)
                    params = [json.dumps(match, default=str)]
                count_sql = _checked(_count_sql(t, match), open_schemas, f"op='{op}'")
            # The SQL built here goes through the same check as a query received.
            checked = _checked(sql, open_schemas, f"op='{op}'")
        sql = checked.sql
        _no_function_named(rc.key, project_ref,
                           checked.attributes | (count_sql.attributes if count_sql else frozenset()))

        if dry_run:
            out: dict = {"dry_run": True, "op": op, "project_ref": project_ref,
                         "query": sql, "parameters": params}
            if count_sql is not None:
                n = _run(rc.key, project_ref, count_sql.sql, [params[-1]], read_only=True)
                out["would_affect"] = (n[0] or {}).get("n") if n else 0
            return out
        return _answer(op, _run(rc.key, project_ref, sql, params))
