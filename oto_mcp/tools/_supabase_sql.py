"""What SQL `supabase_act` sends to a Supabase project — judged on Postgres's own parse tree.

Decided 15/12/2026: the writes on an org's Supabase database stop at its ROWS. The
structure and the rights of the database (tables, columns, indexes, roles, grants,
settings, extensions) stay out of reach, whatever the op.

The statement is parsed by `pglast` — libpg_query, the parser of Postgres itself — and
judged on its tree, never on its text: a comment, a string, a dollar-quoted body or an
unusual spelling cannot hide a word from it. `check` refuses, or returns the statement to
send and the names left for the database to settle.

What the tree guarantees:

- exactly ONE statement, of type SELECT, INSERT, UPDATE or DELETE;
- the whole tree, CTEs and subqueries included, holds no other statement: a CTE or a
  subquery only reads (SELECT);
- no SELECT INTO (it creates a table), no row-locking clause (`FOR UPDATE`: each call is
  its own transaction, a lock would end with it), no `ORDER BY … USING` operator;
- UPDATE and DELETE carry a WHERE (`WHERE true` says "every row" out loud);
- every table is qualified by its schema (`public.leads`), unless it names a CTE the
  statement can see — never for the table written — and that schema is open: `public`,
  plus the schemas the connection opens (`schemas_open`);
- every function called is one of `FUNCTIONS` — usual functions without side effects —
  and is SENT qualified by `pg_catalog`: an unqualified call gets the prefix written in
  front of its name, so the search path cannot resolve it to a function of the same name
  in another schema. The statement sent is parsed and judged again;
- every type is `pg_catalog`'s, sent qualified the same way (a cast to an extension's or
  the org's type fails in Postgres as unknown) — save one form, `NULL::schema.table` with
  the schema open, the row type the table ops read their JSON through;
- an operator, operator class, collation or sampling method qualified by a schema
  (`OPERATOR(s.op)`, `= ANY` on a subquery, `ON CONFLICT (c s.opclass)`, `COLLATE s.c`,
  `TABLESAMPLE s.m`) names `pg_catalog`.

What the tree cannot settle alone, and how it is handled:

- attribute notation. Postgres reads `t.x` as the column `x` of `t` and, when `t` has no
  such column, as the CALL `x(t)` — likewise the field `x` of `(expr).x`. Which one it is
  depends on the database's columns. `check` returns those names (`attributes`); the
  caller asks the database, before running, whether a function outside `pg_catalog` bears
  one of them (`FUNCTION_NAMES_SQL`), and refuses the statement if so. `pg_catalog`'s own
  functions that take a whole row (`to_json`, `row_to_json`, `pg_typeof`, `count`…) have no
  side effects; a single unqualified name (`x`) is never a call. The lookup and the run are
  two requests: a function created in between, by someone else, is not seen.

What is NOT guaranteed:

- an UNQUALIFIED operator (`=`, `->>`, `||`, LIKE…) resolves as Postgres resolves it.
  `pg_catalog` comes first in the search path, so a built-in operator on built-in types
  wins; an operator the org defined for its own types, or a better match for a mix of
  types, may be chosen. Rewriting operators as `OPERATOR(pg_catalog.op)` would change their
  precedence, so it is not done;
- the database's own objects run as they are defined: a trigger, a column default, a
  view, a rule, a domain's CHECK (`NULL::schema.table` over a domain included) execute
  their functions. They are the org's, set outside this tool, which cannot create them.

The table ops of `supabase_act` build their SQL themselves; it goes through the same
`check`, so the one rule holds for every statement sent.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from pglast import ast, parse_sql
from pglast.parser import ParseError

#: The statement types served.
STATEMENTS = (ast.SelectStmt, ast.InsertStmt, ast.UpdateStmt, ast.DeleteStmt)

#: Always open.
PUBLIC = "public"

#: Never open, even when a connection lists them: the schemas Supabase runs its own
#: services in, and Postgres's (every `pg_*` schema too, see `schemas_open`).
RESERVED_SCHEMAS = frozenset({
    "auth", "storage", "realtime", "_realtime", "extensions", "graphql", "graphql_public",
    "net", "pgbouncer", "pgsodium", "pgsodium_masks", "vault", "supabase_functions",
    "supabase_migrations", "_analytics", "_supavisor", "cron", "pgmq", "pgtle",
    "information_schema",
})

#: The functions a statement may call: usual SQL functions that change nothing outside
#: the value they return. Anything else — a function of the org's own schemas, a
#: sequence (`nextval`), a setting, a file, a network call, a lock, a sleep — is refused.
FUNCTIONS = frozenset("""
count sum avg min max bool_and bool_or every array_agg string_agg json_agg jsonb_agg
json_object_agg jsonb_object_agg stddev stddev_pop stddev_samp variance var_pop var_samp
percentile_cont percentile_disc mode
row_number rank dense_rank percent_rank cume_dist ntile lag lead first_value last_value
nth_value
lower upper initcap length char_length character_length octet_length btrim ltrim rtrim
substring substr left right replace concat concat_ws position strpos split_part
starts_with regexp_replace regexp_match regexp_matches regexp_split_to_array
regexp_split_to_table regexp_like regexp_count regexp_substr regexp_instr lpad rpad
repeat reverse format md5 sha256 translate overlay normalize is_normalized quote_ident
quote_literal quote_nullable to_hex ascii chr encode decode similar_to_escape
abs round ceil ceiling floor trunc mod power pow sqrt cbrt exp ln log log10 sign div
random width_bucket
now clock_timestamp statement_timestamp transaction_timestamp date_trunc date_part
extract date_bin age to_char to_date to_timestamp to_number make_date make_time
make_timestamp make_timestamptz make_interval justify_days justify_hours
justify_interval timezone overlaps isfinite
gen_random_uuid
to_json to_jsonb row_to_json array_to_json json_build_object jsonb_build_object
json_build_array jsonb_build_array json_object jsonb_object json_populate_record
json_populate_recordset jsonb_populate_record jsonb_populate_recordset json_to_record
json_to_recordset jsonb_to_record jsonb_to_recordset jsonb_set jsonb_set_lax
jsonb_insert jsonb_strip_nulls json_strip_nulls json_array_length jsonb_array_length
json_array_elements jsonb_array_elements json_array_elements_text
jsonb_array_elements_text json_each jsonb_each json_each_text jsonb_each_text
json_object_keys jsonb_object_keys json_extract_path jsonb_extract_path
json_extract_path_text jsonb_extract_path_text jsonb_path_query jsonb_path_query_array
jsonb_path_query_first jsonb_path_exists jsonb_path_match json_typeof jsonb_typeof
jsonb_pretty
array_length array_lower array_upper array_ndims array_dims cardinality unnest
array_position array_positions array_remove array_replace array_append array_prepend
array_cat array_to_string string_to_array generate_series generate_subscripts
num_nulls num_nonnulls
to_tsvector to_tsquery plainto_tsquery phraseto_tsquery websearch_to_tsquery ts_rank
ts_rank_cd ts_headline
""".split())

_CATALOG = "pg_catalog"
_SEP = re.compile(r"[\s,;]+")

#: The slots that carry a possibly schema-qualified name of an operator, an operator
#: class, a collation or a sampling method (functions and types are judged on their own).
_QUALIFIED_NAMES: dict[type, tuple[str, ...]] = {
    ast.A_Expr: ("name",),
    ast.SubLink: ("operName",),
    ast.IndexElem: ("opclass", "collation"),
    ast.CollateClause: ("collname",),
    ast.RangeTableSample: ("method",),
    ast.ObjectWithArgs: ("objname",),
}

#: The functions outside `pg_catalog` named like one of `$1` (a JSON array of names):
#: the attribute names `check` returns that Postgres could read as a call.
FUNCTION_NAMES_SQL = (
    "SELECT DISTINCT p.proname::text AS name FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname <> 'pg_catalog' "
    "AND p.proname::text IN (SELECT json_array_elements_text($1::json))")


class Refused(ValueError):
    """A statement, or a connection setting, outside what the tool serves."""


@dataclass(frozen=True)
class Checked:
    """A statement `check` let through: the text to send, and the attribute names the
    database must not know as functions (`FUNCTION_NAMES_SQL`)."""
    sql: str
    attributes: frozenset[str]


def names(value: Any) -> list[str]:
    """A connection setting listing names: commas, semicolons or blanks between them."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else _SEP.split(str(value))
    return [s for s in (str(i).strip() for i in items) if s]


def schemas_open(declared: Any) -> frozenset[str]:
    """`public` and the schemas the connection opens. A reserved schema listed there is
    refused, never dropped: the connection says something the tool will not do."""
    extra = set(names(declared))
    reserved = sorted(s for s in extra if s in RESERVED_SCHEMAS or s.startswith("pg_"))
    if reserved:
        raise Refused(f"the Supabase connection opens {', '.join(reserved)}: Supabase's and "
                      "Postgres's own schemas cannot be opened — an org admin removes them "
                      "from the connection")
    return frozenset({PUBLIC} | extra)


def _strings(nodes: Optional[Iterable]) -> tuple[str, ...]:
    return tuple(n.sval for n in nodes or () if isinstance(n, ast.String))


def _kind(node: ast.Node) -> str:
    """`AlterTableStmt` → `ALTER TABLE`."""
    return re.sub(r"(?<!^)(?=[A-Z])", " ", type(node).__name__.removesuffix("Stmt")).upper()


def _is_null(node: Any) -> bool:
    return isinstance(node, ast.A_Const) and bool(node.isnull)


class _Walk:
    """One walk of the tree under `root`, the statement itself (one of `STATEMENTS`)."""

    def __init__(self, root: ast.Node, schemas: frozenset[str]):
        self.root, self.schemas = root, schemas
        self.attributes: set[str] = set()
        #: Where `pg_catalog.` is written in front of an unqualified function or type.
        self.qualify: set[int] = set()
        #: The `TypeName`s of `NULL::schema.table` (by identity).
        self.row_types: set[int] = set()

    def schema(self, name: str, what: str) -> None:
        if name not in self.schemas:
            raise Refused(f"{what} is in schema {name}, which is not open to this tool "
                          f"(open: {', '.join(sorted(self.schemas))})")

    def visit(self, node: Any, ctes: frozenset[str]) -> None:
        if isinstance(node, (list, tuple)):
            for n in node:
                self.visit(n, ctes)
            return
        if not isinstance(node, ast.Node):
            return
        self.judge(node, ctes)
        slots = type(node).__slots__
        with_clause = getattr(node, "withClause", None) if "withClause" in slots else None
        if with_clause is not None:
            listed = [c.ctename for c in with_clause.ctes or ()]
            for i, cte in enumerate(with_clause.ctes or ()):
                # Recursive: every CTE of the list sees all of them; otherwise only the
                # earlier ones. A name it cannot see resolves to a real table.
                seen = listed if with_clause.recursive else listed[:i]
                self.visit(cte, ctes | frozenset(seen))
            ctes = ctes | frozenset(listed)
        for slot in slots:
            if slot != "withClause":
                self.visit(getattr(node, slot), ctes)

    def unqualified(self, location: Optional[int], what: str) -> None:
        if location is None or location < 0:
            raise Refused(f"{what}: cannot be qualified with pg_catalog")
        self.qualify.add(location)

    def judge(self, node: ast.Node, ctes: frozenset[str]) -> None:
        if (node is not self.root and type(node).__name__.endswith("Stmt")
                and not isinstance(node, ast.SelectStmt)):
            raise Refused(f"a CTE or a subquery only reads (SELECT): it holds a "
                          f"{_kind(node)}")
        if isinstance(node, ast.SelectStmt):
            if node.intoClause is not None:
                raise Refused("SELECT INTO creates a table: refused")
            if node.lockingClause:
                raise Refused("row locks (FOR UPDATE, FOR SHARE…) are refused: each call is "
                              "its own transaction")
        elif isinstance(node, ast.RangeVar):
            if node.catalogname:
                raise Refused(f"table {node.catalogname}.{node.schemaname}.{node.relname}: "
                              "name it schema.table, without the database")
            if node.schemaname is None:
                if node.relname not in ctes:
                    raise Refused(f"table {node.relname}: qualify it with its schema "
                                  f"(e.g. public.{node.relname})")
            else:
                self.schema(node.schemaname, f"table {node.schemaname}.{node.relname}")
        elif isinstance(node, ast.FuncCall):
            parts = _strings(node.funcname)
            fn = parts[-1] if parts else ""
            if len(parts) > 2 or (len(parts) == 2 and parts[0] != _CATALOG) or fn not in FUNCTIONS:
                raise Refused(f"function {'.'.join(parts)} is not among the functions this "
                              "tool allows (usual SQL functions without side effects)")
            if len(parts) == 1:
                self.unqualified(node.location, f"function {fn}")
        elif isinstance(node, ast.TypeCast):
            parts = _strings(node.typeName.names) if node.typeName is not None else ()
            if _is_null(node.arg) and len(parts) == 2 and parts[0] != _CATALOG:
                self.row_types.add(id(node.typeName))
        elif isinstance(node, ast.TypeName):
            parts = _strings(node.names)
            if len(parts) == 1:
                self.unqualified(node.location, f"type {parts[0]}")
            elif parts and parts[0] != _CATALOG:
                if id(node) not in self.row_types:
                    raise Refused(f"type {'.'.join(parts)}: only Postgres's own types "
                                  "(pg_catalog), save NULL::schema.table")
                self.schema(parts[0], f"type {'.'.join(parts)}")
        elif isinstance(node, ast.SortBy):
            if node.useOp:
                raise Refused("ORDER BY … USING an operator is refused: write ASC or DESC")
        elif isinstance(node, ast.ColumnRef):
            # `t.x`, `s.t.x`: every name after the first may be read as a call.
            self.attributes.update(_strings(node.fields)[1:])
        elif isinstance(node, ast.A_Indirection):
            self.attributes.update(_strings(node.indirection))
        for slot in _QUALIFIED_NAMES.get(type(node), ()):
            parts = _strings(getattr(node, slot))
            if len(parts) > 1 and parts[0] != _CATALOG:
                raise Refused(f"{'.'.join(parts)}: only Postgres's own operators, operator "
                              "classes, collations and methods (pg_catalog) may be named "
                              "with a schema")


def _judge(query: str, schemas: frozenset[str]) -> _Walk:
    try:
        parsed = parse_sql(query)
    except ParseError as e:
        raise Refused(f"not a valid Postgres statement: {e}") from None
    if not parsed:
        raise Refused("the query holds no statement")
    if len(parsed) > 1:
        raise Refused("ONE statement per call (split them, each one confirmed)")
    stmt = parsed[0].stmt
    if not isinstance(stmt, STATEMENTS):
        raise Refused(f"only SELECT, INSERT, UPDATE or DELETE run here, not {_kind(stmt)}: "
                      "the tool writes rows, never the structure, the rights or the "
                      "settings of the database")
    if isinstance(stmt, (ast.UpdateStmt, ast.DeleteStmt)) and stmt.whereClause is None:
        verb = "UPDATE" if isinstance(stmt, ast.UpdateStmt) else "DELETE"
        raise Refused(f"{verb} without WHERE is refused — a mass write goes through a "
                      "filter (WHERE true if you truly mean every row)")
    target = getattr(stmt, "relation", None)
    if target is not None and target.schemaname is None:
        # The table written is never a CTE: an unqualified name resolves through the
        # search path, whatever the WITH names.
        raise Refused(f"table {target.relname}: qualify it with its schema "
                      f"(e.g. public.{target.relname})")
    walk = _Walk(stmt, schemas)
    walk.visit(stmt, frozenset())
    return walk


def check(query: Optional[str], schemas: frozenset[str]) -> Checked:
    """Refuses (`Refused`) unless `query` is ONE statement this tool serves (module doc);
    otherwise returns it with every function and type qualified by `pg_catalog`, judged
    again as sent, and its attribute names to look up before it runs."""
    if not isinstance(query, str) or not query.strip():
        raise Refused("the query is empty")
    walk = _judge(query, schemas)
    sql = query
    for at in sorted(walk.qualify, reverse=True):
        sql = f"{sql[:at]}{_CATALOG}.{sql[at:]}"
    sent = _judge(sql, schemas)
    if sent.qualify:
        raise Refused("the statement could not be sent with its functions and types "
                      "qualified by pg_catalog")
    return Checked(sql, frozenset(sent.attributes))
