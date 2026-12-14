"""Supabase — EVERY write, in one tool: `supabase_act` (14/12/2026).

`tools/supabase.py` only reads (projects, auth config, logs) and stays that way: the
writes live in their OWN tool, because an MCP client authorizes TOOLS, not ops (`ACTE`,
convention `<ns>_act` of 17/10/2026, same shape as `silae_act`).

Same credential as the reads — the Management API PAT (`sbp_…`) — and one endpoint,
`POST /v1/projects/{ref}/database/query` (`oto.tools.supabase.run_query`). It runs as the
project's privileged role: Row Level Security does NOT apply. No PostgREST: it would need
a second credential (the project's service key).

- `insert_rows` / `upsert_rows`: rows into a table; `upsert_rows` names its conflict
  columns (`on_conflict`), the other given columns are updated.
- `update_rows`: `values` on the rows equal to `match` (required, non-empty).
- `delete_rows`: the rows equal to `match` (required, non-empty) — never a whole table.
- `execute_sql`: ONE statement, values bound by `parameters` ($1, $2…). An UPDATE or
  DELETE without WHERE, and TRUNCATE, are refused: a mass delete goes through a filter.

The table ops never splice a value into the SQL: the identifiers are quoted, the values
travel as ONE JSON parameter read through `json_populate_record(set)` typed by the table's
own row type, so Postgres casts each value to its column's type.

⚠️ Gates: the org's access level (`providers/supabase.ACCESS_LEVELS`): `read` — the
DEFAULT, so every PAT installed while Supabase was read-only keeps reading — serves none of
these ops; an org admin sets `full`. Then the MCP client's confirmation (`ACTE`). The real
boundary is the PAT's owner: a Management API token reaches every project they can.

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


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _ident(name: Optional[str], what: str) -> str:
    """A Postgres identifier, quoted (`"` doubled): never spliced raw."""
    if not isinstance(name, str) or not name.strip():
        raise _bad(f"{what} must be a non-empty name")
    if "\x00" in name:
        raise _bad(f"{what} contains a NUL byte")
    return '"' + name.replace('"', '""') + '"'


def _table(schema: Optional[str], table: Optional[str]) -> str:
    return f"{_ident(schema or 'public', 'schema')}.{_ident(table, 'table')}"


def _columns(d: dict, what: str) -> list[str]:
    if not isinstance(d, dict) or not d:
        raise _bad(f"{what} must be a non-empty object {{column: value}}")
    return list(d)


# --- execute_sql: one statement, no unfiltered mass write ---------------------

_DOLLAR = re.compile(r"\$([A-Za-z_][A-Za-z_0-9]*)?\$")


def _code_only(sql: str) -> str:
    """`sql` with its strings, quoted identifiers, dollar-quoted bodies and comments
    blanked to spaces — what is left is the statement's own words and punctuation."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif c == "/" and sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                raise _bad("execute_sql: unterminated /* comment")
            i = j
            out.append(" ")
        elif c in ("'", '"'):
            j = i + 1
            while True:
                j = sql.find(c, j)
                if j < 0:
                    raise _bad(f"execute_sql: unterminated {c} quote")
                if sql.startswith(c * 2, j):
                    j += 2
                    continue
                break
            i = j + 1
            out.append(" ")
        elif c == "$" and (m := _DOLLAR.match(sql, i)):
            tag = m.group(0)
            j = sql.find(tag, m.end())
            if j < 0:
                raise _bad(f"execute_sql: unterminated {tag} quote")
            i = j + len(tag)
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _check_statement(query: Optional[str]) -> str:
    if not isinstance(query, str) or not query.strip():
        raise _bad("op='execute_sql' needs query")
    code = _code_only(query).strip()
    body = code.rstrip(";").strip()
    if not body:
        raise _bad("execute_sql: query holds no statement")
    if ";" in body:
        raise _bad("execute_sql: ONE statement per call (split them, each one confirmed)")
    words = body.lower().split()
    first = words[0]
    if first == "truncate":
        raise _bad("execute_sql: TRUNCATE is refused — delete_rows with a match, or a "
                   "DELETE with a WHERE")
    # A data-modifying CTE (`WITH d AS (DELETE …)`) is checked on its own words too.
    for verb in ("update", "delete"):
        if verb in words and not re.search(r"\bwhere\b", body, re.IGNORECASE):
            raise _bad(f"execute_sql: {verb.upper()} without WHERE is refused — a mass "
                       "write goes through a filter (WHERE true if you truly mean every row)")
    return query


# --- the table ops, as one parameterised statement each -------------------------

def _insert_sql(t: str, rows: list[dict], on_conflict: Optional[list[str]]) -> str:
    cols: list[str] = []
    for r in rows:
        for k in _columns(r, "each row"):
            if k not in cols:
                cols.append(k)
    q = ", ".join(_ident(c, "column") for c in cols)
    sql = f"INSERT INTO {t} ({q}) SELECT {q} FROM json_populate_recordset(NULL::{t}, $1::json)"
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
            f"FROM json_populate_record(NULL::{t}, $1::json) AS _v, "
            f"json_populate_record(NULL::{t}, $2::json) AS _m "
            f"WHERE {_where(match, '_m')} RETURNING _t.*")


def _delete_sql(t: str, match: dict) -> str:
    return (f"DELETE FROM {t} AS _t USING json_populate_record(NULL::{t}, $1::json) AS _m "
            f"WHERE {_where(match, '_m')} RETURNING _t.*")


def _count_sql(t: str, match: dict) -> str:
    return (f"SELECT count(*)::int AS n FROM {t} AS _t, "
            f"json_populate_record(NULL::{t}, $1::json) AS _m WHERE {_where(match, '_m')}")


def _answer(op: str, rows: list) -> dict:
    out: dict = {"op": op, "count": len(rows), "rows": rows[:MAX_RETURNED]}
    if len(rows) > MAX_RETURNED:
        out["rows_truncated"] = True
    return out


def register(mcp: FastMCP) -> None:
    from oto.tools.supabase import client as sb

    def _token() -> str:
        key, _ = access.resolve_api_key("supabase")
        return key

    def _run(project_ref: str, query: str, parameters: Optional[list],
             read_only: bool = False) -> list:
        from oto.tools.common.errors import UpstreamHTTPError

        try:
            return sb.run_query(project_ref, query, parameters=parameters,
                                read_only=read_only, token=_token())
        except UpstreamHTTPError as e:
            body = e.body if isinstance(e.body, str) else json.dumps(e.body)[:800]
            raise _bad(f"Supabase {e.status_code}: {body}") from None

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
        """⚠️ WRITES into a Supabase project's Postgres database, as its privileged role
        (Row Level Security does NOT apply). Reading the projects is
        `supabase_list_projects`; prepare with dry_run=true and show it first.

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
        - "execute_sql" (`query`; optional `parameters` bound to $1, $2…): ONE statement
          (DDL, DML, a function call). UPDATE/DELETE without WHERE and TRUNCATE are
          refused. Put values in `parameters`, never in the query text.

        Answer: `count` (rows written / returned) and up to 50 of them (`rows`).
        dry_run=true returns the SQL and parameters it would run without running them;
        for update_rows/delete_rows it also counts, read-only, how many rows `match`
        selects now (`would_affect`).

        The org's access level must be `full`: at `read` (the default) this tool is not
        served.

        Args:
            op: the write to make.
            project_ref: the project ref (20 lowercase letters), from
                supabase_list_projects.
            table: table name (table ops).
            schema: schema name, default "public".
            rows: insert_rows / upsert_rows — the rows, [{column: value}].
            on_conflict: upsert_rows — the conflict columns, e.g. ["id"] or ["email"].
            values: update_rows — {column: new value}.
            match: update_rows / delete_rows — {column: value} every targeted row equals.
            query: execute_sql — one SQL statement.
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

        count_sql: Optional[str] = None
        if op == "execute_sql":
            sql, params = _check_statement(query), parameters
        else:
            t = _table(schema, table)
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
                count_sql = _count_sql(t, match)

        if dry_run:
            out: dict = {"dry_run": True, "op": op, "project_ref": project_ref,
                         "query": sql, "parameters": params}
            if count_sql is not None:
                n = _run(project_ref, count_sql, [params[-1]], read_only=True)
                out["would_affect"] = (n[0] or {}).get("n") if n else 0
            return out
        return _answer(op, _run(project_ref, sql, params))
