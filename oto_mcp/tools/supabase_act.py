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
`{column, op, value}`, ANDed, `op` from a closed list (`FILTER_OPS`). An update or a
delete touches at most `max_affected` rows (default `MAX_AFFECTED`, at most
`MAX_AFFECTED_CAP`): the cap is checked in the SAME statement (`_capped`), which fails —
and so writes nothing — when the filter selects more. It counts the rows of the table
named only: the rows a foreign-key cascade or a trigger of the org's own changes elsewhere
are not in it.

What the construction guarantees:
- an identifier (schema, table, column) matches `_IDENT` — letters, digits, underscore —
  and is sent between double quotes: never spliced raw, never a keyword or an expression;
  a column is never one of Postgres's system columns (`SYSTEM_COLUMNS`);
- a value never enters the SQL text: the values travel as JSON parameters, read through
  `pg_catalog.json_populate_record(set)` typed by the table's own row type, so Postgres
  casts each one to its column's type;
- every function and type is `pg_catalog`'s, named with its schema; a column is always
  written unqualified (`"col"`, never `t."col"`), so Postgres never reads it as a call;
- the relation is an ordinary or a partitioned table (`pg_class.relkind` read first,
  `TABLE_KINDS`): never a view, a foreign table or another kind; an update or a delete of
  an ordinary table names it `ONLY`, so the tables that inherit from it are not reached.
  A partitioned table's partitions are written, whatever their schema: their rows ARE
  the table's;
- the table is in `public` or in a schema the connection opens; Supabase's and Postgres's
  own schemas never open (`RESERVED_SCHEMAS`);
- the project is one the connection lists as open to writes — none listed, none open,
  since a Management API token reaches every project of its owner;
- the answer carries the primary key and the columns written, never the whole row.
What it does not change: the comparison operators are Postgres's for the column's type
(an extension's type brings its own); the database's own triggers, defaults and rules run
as they are defined — the org's objects, which this tool cannot create. And a filter
reads: the `full` level reads the open schemas too, through `where` and the answer.

⚠️ Gates, in order: the org's access level (`providers/supabase.ACCESS_LEVELS`): `read` —
the DEFAULT, so every PAT installed while Supabase was read-only keeps reading — serves
none of these ops; an org admin sets `full`. Then the connection's reach (non-secret
fields, `providers/supabase.py`), set by the member who sets the token: the projects and
the schemas open to writes. Then the MCP client's confirmation (`ACTE`).

Errors: the connector is `erreurs_tues` (`providers/supabase.py`): an error message can
quote a value, so the call log and Sentry keep its code only (`data.code`).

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

#: op → the arguments it uses besides `op`, `project_ref`, `table`, `dry_run`.
_USES: dict[str, tuple[str, ...]] = {
    "insert_rows": ("schema", "rows"),
    "upsert_rows": ("schema", "rows", "on_conflict"),
    "update_rows": ("schema", "values", "where", "max_affected"),
    "delete_rows": ("schema", "where", "max_affected"),
}

#: Rows one insert/upsert call sends at most — the platform's batch cap (`effets.LOT_MAX`;
#: `insert_rows` is declared in `effets.LOTS`, `upsert_rows` — classed as destroying, since
#: it overwrites — is held to the same cap here).
MAX_ROWS = 50
#: Rows echoed back in the answer at most; `count` always says how many there were.
MAX_RETURNED = 50
#: Rows one update or delete touches at most, by default and at the most.
MAX_AFFECTED = 50
MAX_AFFECTED_CAP = 1000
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
#: Postgres's system columns: never written, filtered on, nor returned.
SYSTEM_COLUMNS = frozenset({"ctid", "xmin", "xmax", "cmin", "cmax", "tableoid"})
#: `pg_class.relkind` of the relations written: ordinary (`r`) and partitioned (`p`).
TABLE_KINDS = frozenset({"r", "p"})

#: The filter operators: comparisons, `in` (a list of values), and the two null tests.
FILTER_OPS = ("=", "<>", "<", "<=", ">", ">=", "in", "is null", "is not null")

#: A schema, table or column name this tool writes: letters, digits, underscore.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
#: A project ref, as the lib checks it.
_PROJECT_REF = re.compile(r"[a-z]{20}")
_SEP = re.compile(r"[\s,;]+")
#: The text of the error the cap raises, recognised in Supabase's answer.
_CAP_MARK = "supabase_act: max_affected exceeded, rows: "

#: The kind of the relation, and its primary key columns. `$1` schema, `$2` table.
TABLE_SQL = (
    "SELECT c.relkind::pg_catalog.text AS kind, "
    "pg_catalog.array_to_json(ARRAY(SELECT a.attname::pg_catalog.text "
    "FROM pg_catalog.pg_index i JOIN pg_catalog.pg_attribute a "
    "ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
    "WHERE i.indrelid = c.oid AND i.indisprimary ORDER BY a.attnum)) AS pk "
    "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = $1 AND c.relname = $2")


def _bad(msg: str, code: str = "supabase_bad_request") -> McpError:
    """A refusal; its `code` is what the call log and Sentry keep (`erreurs_tues`)."""
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg, data={"code": code}))


def _ident(name: Any, what: str) -> str:
    """A Postgres identifier, checked against `_IDENT` then double-quoted."""
    if not isinstance(name, str) or not _IDENT.fullmatch(name):
        raise _bad(f"{what} must be a name of letters, digits and underscores "
                   f"(at most 63, not starting with a digit), got {name!r}")
    return f'"{name}"'


def _column(name: Any, what: str) -> str:
    """A column: an identifier, never a system column."""
    quoted = _ident(name, what)
    if name.lower() in SYSTEM_COLUMNS:
        raise _bad(f"{what}: {name} is a system column, refused")
    return quoted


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
                   "Postgres's own schemas cannot be opened — whoever set the Supabase "
                   "token removes them from the connection", "supabase_schema_reserved")
    return frozenset({PUBLIC} | extra)


def _project_open(project_ref: str, config: dict) -> None:
    """The project is one the connection lists — none listed, none open."""
    listed = _names(config.get(PROJECTS_FIELD))
    if not listed:
        raise _bad("no Supabase project is open to writes: whoever set the Supabase token "
                   "lists the project refs this tool may write to in the Supabase "
                   "connection (field 'Projects open to writes')", "supabase_project_closed")
    if project_ref not in listed:
        raise _bad(f"project {project_ref} is not open to writes (open: {', '.join(listed)}); "
                   "whoever set the Supabase token adds it in the Supabase connection",
                   "supabase_project_closed")


def _schema(schema: Optional[str], open_schemas: frozenset[str]) -> str:
    """The schema written, one the connection opens (`public` by default)."""
    name = PUBLIC if schema is None else schema
    _ident(name, "schema")
    if name not in open_schemas:
        raise _bad(f"schema {name!r} is not open to this tool (open: "
                   f"{', '.join(sorted(open_schemas))}); whoever set the Supabase token "
                   "opens a schema of its own in the Supabase connection",
                   "supabase_schema_closed")
    return name


def _columns(d: Any, what: str) -> list[str]:
    if not isinstance(d, dict) or not d:
        raise _bad(f"{what} must be a non-empty object {{column: value}}")
    for k in d:
        _column(k, f"{what} column")
    return list(d)


def _unique(*groups: list[str]) -> list[str]:
    out: list[str] = []
    for g in groups:
        out.extend(c for c in g if c not in out)
    return out


def _returning(cols: list[str]) -> str:
    return ", ".join(_column(c, "column") for c in cols)


def _record(t: str, n: int) -> str:
    """The row `$n` (a JSON object) typed by the table's row type."""
    return f"pg_catalog.json_populate_record(NULL::{t}, ${n}::pg_catalog.json)"


def _where(t: str, where: Any, first: int) -> tuple[str, list[str], list[str]]:
    """The structured filter → `(SQL condition, parameters from $first on, its columns)`.

    Each condition compares the UNQUALIFIED column of the table written to a value read,
    in a subquery, from its own JSON parameter typed by the row type: `"c" = (SELECT "c"
    FROM pg_catalog.json_populate_record(NULL::t, $k::pg_catalog.json))`. Inside the
    subquery the name is the parameter row's column; outside it, the table's."""
    if not isinstance(where, list) or not where:
        raise _bad("where must be a non-empty list of {column, op, value}: an update or a "
                   "delete goes through a filter")
    parts: list[str] = []
    params: list[str] = []
    columns: list[str] = []
    for i, cond in enumerate(where):
        if not isinstance(cond, dict) or not set(cond) <= {"column", "op", "value"}:
            raise _bad(f"where[{i}] must be an object {{column, op, value}}")
        c = _column(cond.get("column"), f"where[{i}].column")
        columns.append(cond["column"])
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
            parts.append(f"({c} IN (SELECT {c} FROM pg_catalog.json_populate_recordset("
                         f"NULL::{t}, ${n}::pg_catalog.json)))")
        else:
            if value is None:
                raise _bad(f"where[{i}]: '{op}' takes a value — 'is null' tests a null")
            params.append(json.dumps({cond["column"]: value}, default=str))
            parts.append(f"({c} {op} (SELECT {c} FROM {_record(t, n)}))")
    return " AND ".join(parts), params, _unique(columns)


def _max_affected(value: Any) -> int:
    if value is None:
        return MAX_AFFECTED
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_AFFECTED_CAP:
        raise _bad(f"max_affected must be a whole number from 1 to {MAX_AFFECTED_CAP}")
    return value


# --- the table ops, as one parameterised statement each -------------------------

def _insert_sql(t: str, rows: list[dict], on_conflict: Optional[list[str]],
                returned: list[str]) -> str:
    cols: list[str] = []
    for r in rows:
        for k in _columns(r, "each row"):
            if k not in cols:
                cols.append(k)
    q = ", ".join(_column(c, "column") for c in cols)
    sql = (f"INSERT INTO {t} ({q}) SELECT {q} "
           f"FROM pg_catalog.json_populate_recordset(NULL::{t}, $1::pg_catalog.json)")
    if on_conflict is not None:
        keys = [_column(c, "on_conflict column") for c in on_conflict]
        rest = [c for c in cols if c not in on_conflict]
        if rest:
            # EXCLUDED."c": `c` is in the column list of the INSERT, so a real column.
            sets = ", ".join(f"{_column(c, 'column')} = EXCLUDED.{_column(c, 'column')}"
                             for c in rest)
            sql += f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {sets}"
        else:
            sql += f" ON CONFLICT ({', '.join(keys)}) DO NOTHING"
    return f"{sql} RETURNING {_returning(_unique(returned, cols))}"


def _capped(write: str, n: int) -> str:
    """`write` (an UPDATE or DELETE … RETURNING) under the cap `$n`, in ONE statement:
    past the cap, the outer query raises — Postgres then undoes the whole statement."""
    return (f"WITH w AS ({write}), "
            "c AS (SELECT pg_catalog.count(*) AS n FROM w) "
            "SELECT w.* FROM w, c WHERE CASE WHEN c.n > "
            f"${n}::pg_catalog.int8 THEN ('{_CAP_MARK}' || c.n::pg_catalog.text)"
            "::pg_catalog.int4 = 0 ELSE true END")


def _update_sql(target: str, t: str, values: dict, condition: str, returned: list[str],
                cap: int) -> str:
    cols = ", ".join(_column(c, "values column") for c in values)
    return _capped(f"UPDATE {target} SET ({cols}) = (SELECT {cols} FROM {_record(t, 1)}) "
                   f"WHERE {condition} RETURNING {_returning(returned)}", cap)


def _delete_sql(target: str, condition: str, returned: list[str], cap: int) -> str:
    return _capped(f"DELETE FROM {target} WHERE {condition} "
                   f"RETURNING {_returning(returned)}", cap)


def _count_sql(target: str, condition: str) -> str:
    return (f"SELECT pg_catalog.count(*)::pg_catalog.int4 AS n FROM {target} "
            f"WHERE {condition}")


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
            if _CAP_MARK in body:
                rows = body.split(_CAP_MARK, 1)[1].split('"', 1)[0].split("\\", 1)[0]
                raise _bad(f"the filter selects {rows} rows, above max_affected: nothing "
                           "was written — narrow the filter, or raise max_affected "
                           f"(at most {MAX_AFFECTED_CAP})", "supabase_max_affected") from None
            raise _bad(f"Supabase {e.status_code}: {body[:MAX_ERROR_CHARS]}",
                       f"supabase_http_{e.status_code}") from None

    def _table(token: str, project_ref: str, schema: str, table: str) -> tuple[str, list[str]]:
        """The relation's kind (`r` or `p` only) and its primary key columns."""
        found = _run(token, project_ref, TABLE_SQL, [schema, table], read_only=True)
        if not found:
            raise _bad(f"table {schema}.{table} not found", "supabase_table_not_found")
        kind, pk = found[0].get("kind"), found[0].get("pk") or []
        if isinstance(pk, str):
            pk = json.loads(pk)
        if kind not in TABLE_KINDS:
            raise _bad(f"{schema}.{table} is not a table (relkind {kind!r}): only ordinary "
                       "and partitioned tables are written", "supabase_not_a_table")
        pk = [str(c) for c in pk]
        unsupported = [c for c in pk if not _IDENT.fullmatch(c)]
        if unsupported:
            # The answer names the primary key: a name this tool cannot write is refused.
            raise _bad(f"{schema}.{table}: primary key column name not supported "
                       f"({', '.join(map(repr, unsupported))}) — this tool writes columns "
                       "named with letters, digits and underscores only",
                       "supabase_primary_key_unsupported")
        return kind, [c for c in pk if c.lower() not in SYSTEM_COLUMNS]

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
        max_affected: Optional[int] = None,
        dry_run: bool = False,
    ) -> Any:
        """⚠️ WRITES rows into a table of a Supabase project's Postgres database, as its
        privileged role (Row Level Security does NOT apply). Rows only, through the four
        ops below: the tool builds the SQL itself and takes none — free SQL writes are not
        offered; for anything beyond rows (schema changes, migrations, SQL of your own),
        use the official Supabase MCP server. Reading the projects is
        `supabase_list_projects`; prepare with dry_run=true and show it first.

        Reach, set in the Supabase connection by whoever set its token: only the projects
        it lists as open to writes (none listed = none open), and only the `public`
        schema plus the schemas it opens (Supabase's own schemas — auth, storage… —
        never). Only ordinary and partitioned tables, not views. Schema, table and column
        names are letters, digits and underscores; system columns (ctid, xmin…) refused.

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
        value). An update or a delete touches at most `max_affected` rows of the table
        (default 50, at most 1000): above it, the call fails and nothing is written. The
        cap counts the table's own rows; what a foreign-key cascade or a trigger changes
        elsewhere is not counted. A partitioned table's partitions are written with it.

        Answer: `count` (rows written) and up to 50 of them (`rows`), each with its
        primary key and the columns written. dry_run=true returns the SQL and parameters
        it would run without running them; for update_rows/delete_rows it also counts,
        read-only, how many rows `where` selects now (`would_affect`, and `would_exceed`
        when that is above `max_affected`).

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
            max_affected: update_rows / delete_rows — rows touched at most (default 50,
                up to 1000).
            dry_run: check everything and return the SQL, without writing.
        """
        if op not in _OPS:
            raise _bad(f"op must be one of {', '.join(_OPS)}")
        if not isinstance(project_ref, str) or not _PROJECT_REF.fullmatch(project_ref):
            raise _bad("project_ref must be a project ref (20 lowercase letters), "
                       "see supabase_list_projects")
        provided = {"schema": schema, "rows": rows, "on_conflict": on_conflict,
                    "values": values, "where": where, "max_affected": max_affected}
        for name, v in provided.items():
            if name not in _USES[op] and v is not None:
                raise _bad(f"op='{op}' does not use {name}")
        _ident(table, "table")

        rc = access.resolve_credential("supabase", want="auto")
        config = rc.config or {}
        _project_open(project_ref, config)
        schema_name = _schema(schema, _open_schemas(config))
        t = f"{_ident(schema_name, 'schema')}.{_ident(table, 'table')}"

        # Every argument is checked before the database is read.
        if op in ("insert_rows", "upsert_rows"):
            if not isinstance(rows, list) or not rows:
                raise _bad(f"op='{op}' needs rows, a non-empty list of {{column: value}}")
            if len(rows) > MAX_ROWS:
                raise _bad(f"op='{op}': {MAX_ROWS} rows per call at most")
            for r in rows:
                _columns(r, "each row")
            if op == "upsert_rows":
                if not on_conflict:
                    raise _bad("op='upsert_rows' needs on_conflict (the unique columns)")
                for c in on_conflict:
                    _column(c, "on_conflict column")
                missing = [c for c in on_conflict if any(c not in r for r in rows)]
                if missing:
                    raise _bad(f"op='upsert_rows': every row must carry {missing}")
        else:
            if op == "update_rows":
                _columns(values, "values")
            _where(t, where, first=1)
            cap = _max_affected(max_affected)

        kind, pk = _table(rc.key, project_ref, schema_name, table)
        # `ONLY`: an ordinary table's update or delete does not reach the tables that
        # inherit from it. A partitioned table's rows ARE its partitions': no `ONLY`.
        target = f"ONLY {t}" if kind == "r" else t

        count: Optional[tuple[str, list[str]]] = None
        if op in ("insert_rows", "upsert_rows"):
            sql = _insert_sql(t, rows, on_conflict if op == "upsert_rows" else None, pk)
            params = [json.dumps(rows, default=str)]
        elif op == "update_rows":
            condition, wparams, _ = _where(t, where, first=2)
            n_cap = 2 + len(wparams)
            sql = _update_sql(target, t, values, condition, _unique(pk, list(values)), n_cap)
            params = [json.dumps(values, default=str), *wparams, str(cap)]
            condition1, wparams1, _ = _where(t, where, first=1)
            count = _count_sql(target, condition1), wparams1
        else:
            condition, wparams, wcols = _where(t, where, first=1)
            sql = _delete_sql(target, condition, pk or wcols, 1 + len(wparams))
            params = [*wparams, str(cap)]
            count = _count_sql(target, condition), wparams

        if dry_run:
            out: dict = {"dry_run": True, "op": op, "project_ref": project_ref,
                         "query": sql, "parameters": params}
            if count is not None:
                n = _run(rc.key, project_ref, count[0], count[1], read_only=True)
                out["would_affect"] = (n[0] or {}).get("n") if n else 0
                out["max_affected"] = cap
                out["would_exceed"] = (out["would_affect"] or 0) > cap
            return out
        return _answer(op, _run(rc.key, project_ref, sql, params))
