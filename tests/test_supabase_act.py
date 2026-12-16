"""`supabase_act` — the row writes on a Supabase project's Postgres (`tools/supabase_act.py`).

What this file locks:
  1. each op → ONE statement the tool builds: identifiers checked then double-quoted,
     system columns refused, values as JSON parameters, never in the SQL text; functions
     and types named with `pg_catalog`; the answer carries the primary key and the
     columns written;
  1b. the relation is read first: only an ordinary (`ONLY` on update and delete) or a
     partitioned table; an update or a delete is capped (`max_affected`) in the same
     statement;
  2. the structured filter: required and non-empty for update and delete, operators from
     a closed list, each value its own parameter;
  3. the refusals: an argument the op does not use, no rows, upsert without its conflict
     columns, a bad project ref, a name outside letters, digits and underscores;
  4. the connection's reach: only the projects it lists (none listed, none open), only
     `public` and the schemas it opens, never a reserved schema;
  5. `dry_run` writes nothing (update/delete count read-only);
  6. a Supabase error body is cut, JSON or text;
  7. the gates that are ours: `ACTE`, and the `read` access level — the default — does
     not cover any op; the values leave masked in the log; errors masked (`erreurs_tues`):
     the call log and Sentry keep their code only.
The request body itself is tested client-side, in the connectors lib.
"""
import asyncio
import json

import pytest
from oto_mcp.mcp_errors import McpError

REF = "abcdefghijklmnopqrst"
OTHER = "tsrqponmlkjihgfedcba"
REC = 'pg_catalog.json_populate_record(NULL::"public"."leads", ${}::pg_catalog.json)'
CAP = ("SELECT pg_catalog.count(*) AS n FROM w) SELECT w.* FROM w, c WHERE CASE WHEN "
       "c.n > ${}::pg_catalog.int8 THEN")


class _Resolved:
    """What `access.resolve_credential` returns: the vault's key, the `meta` as config."""

    def __init__(self, key, config=None):
        self.key, self.config = key, config or {}


@pytest.fixture
def connection(monkeypatch):
    """The Supabase connection's non-secret fields; a test changes them in place."""
    config = {"projects": REF, "schemas": "crm"}
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", account=None:
                        _Resolved("sbp_x", config))
    return config


@pytest.fixture
def relation():
    """What the database answers about the table: its kind and its primary key."""
    return {"kind": "r", "pk": ["id"]}


@pytest.fixture
def reads():
    """The table reads (kind and primary key), apart from the statements run."""
    return []


@pytest.fixture
def calls(monkeypatch, connection, relation, reads):
    seen = []

    def fake(project_ref, query, parameters=None, read_only=False, token=None):
        if "pg_catalog.pg_class" in query:
            reads.append({"read_only": read_only, "parameters": parameters})
            return [] if relation is None else [dict(relation)]
        seen.append({"ref": project_ref, "query": query, "parameters": parameters,
                     "read_only": read_only, "token": token})
        if read_only:
            return [{"n": 7}]
        return [{"id": i} for i in range(60)] if "DELETE" in query else [{"id": 1}]

    # `raising=False`: the shared venv may carry a lib tag older than `run_query`.
    monkeypatch.setattr("oto.tools.supabase.client.run_query", fake, raising=False)
    return seen


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import supabase_act

    m = FastMCP("t")
    supabase_act.register(m)
    return asyncio.run(m.get_tool("supabase_act"))


def _act(**kw):
    return _tool().fn(project_ref=kw.pop("project_ref", REF), **kw)


def _refused(expected, **kw):
    with pytest.raises(McpError) as e:
        _act(**kw)
    assert expected in e.value.error.message, e.value.error.message


def _eq(column, value):
    return {"column": column, "op": "=", "value": value}


# --- the statements built ------------------------------------------------------

def test_insert_is_one_statement_with_values_as_one_json_parameter(calls):
    rows = [{"name": "a'); drop table x; --", "n": 1}, {"name": "b", "n": 2}]
    out = _act(op="insert_rows", table="leads", rows=rows)
    assert out == {"op": "insert_rows", "count": 1, "rows": [{"id": 1}]}
    (c,) = calls
    assert c["query"] == ('INSERT INTO "public"."leads" ("name", "n") SELECT "name", "n" '
                          'FROM pg_catalog.json_populate_recordset(NULL::"public"."leads", '
                          '$1::pg_catalog.json) RETURNING "id", "name", "n"')
    assert json.loads(c["parameters"][0]) == rows
    assert "drop table" not in c["query"]
    assert (c["ref"], c["token"], c["read_only"]) == (REF, "sbp_x", False)


def test_upsert_updates_the_non_key_columns(calls):
    _act(op="upsert_rows", table="leads", schema="crm", rows=[{"email": "e", "n": 1}],
         on_conflict=["email"])
    assert calls[0]["query"].endswith(
        'ON CONFLICT ("email") DO UPDATE SET "n" = EXCLUDED."n" RETURNING "id", "email", "n"')
    assert '"crm"."leads"' in calls[0]["query"]


def test_upsert_with_only_keys_does_nothing_on_conflict(calls):
    _act(op="upsert_rows", table="t", rows=[{"id": 1}], on_conflict=["id"])
    assert 'ON CONFLICT ("id") DO NOTHING' in calls[0]["query"]


def test_update_sets_values_from_a_parameter_and_filters_on_where(calls):
    _act(op="update_rows", table="leads", values={"status": "won"},
         where=[_eq("id", 42), {"column": "deleted_at", "op": "is null"}])
    (c,) = calls
    assert c["query"] == (
        f'WITH w AS (UPDATE ONLY "public"."leads" SET ("status") = (SELECT "status" FROM '
        f'{REC.format(1)}) WHERE ("id" = (SELECT "id" FROM {REC.format(2)})) AND '
        f'("deleted_at" IS NULL) RETURNING "id", "status"), c AS ({CAP.format(3)}'
        " ('supabase_act: max_affected exceeded, rows: ' || c.n::pg_catalog.text)"
        "::pg_catalog.int4 = 0 ELSE true END")
    assert [json.loads(p) for p in c["parameters"][:2]] == [{"status": "won"}, {"id": 42}]
    assert c["parameters"][2] == "50"


@pytest.mark.parametrize("op", ["=", "<>", "<", "<=", ">", ">="])
def test_each_comparison_is_its_own_parameter(calls, op):
    _act(op="delete_rows", table="leads", where=[{"column": "n", "op": op, "value": 3}])
    assert f'("n" {op} (SELECT "n" FROM pg_catalog.json_populate_record(' in calls[0]["query"]
    assert [json.loads(p) for p in calls[0]["parameters"]] == [{"n": 3}, 50]


def test_in_reads_its_list_from_one_parameter(calls):
    _act(op="delete_rows", table="leads",
         where=[{"column": "id", "op": "IN", "value": [1, 2]},
                {"column": "status", "op": "is not null"}])
    q = calls[0]["query"]
    assert ('("id" IN (SELECT "id" FROM pg_catalog.json_populate_recordset('
            'NULL::"public"."leads", $1::pg_catalog.json)))') in q
    assert '("status" IS NOT NULL)' in q
    assert json.loads(calls[0]["parameters"][0]) == [{"id": 1}, {"id": 2}]


def test_delete_answer_is_capped_but_counted(calls):
    out = _act(op="delete_rows", table="leads", where=[_eq("id", 1)])
    assert calls[0]["query"].startswith('WITH w AS (DELETE FROM ONLY "public"."leads" WHERE ')
    assert ' RETURNING "id"), c AS (' in calls[0]["query"]
    assert out["count"] == 60 and len(out["rows"]) == 50 and out["rows_truncated"] is True


@pytest.mark.parametrize("value", ["x'); delete from public.leads where true; --",
                                   "$1", "1 OR 1=1", {"nested": "'"}, ["a", "b"]])
def test_a_value_never_enters_the_sql_text(calls, value):
    """The SQL text is the same whatever the value: the value is only in the parameters."""
    _act(op="update_rows", table="leads", values={"note": 0}, where=[_eq("email", 0)])
    _act(op="update_rows", table="leads", values={"note": value}, where=[_eq("email", value)])
    assert calls[1]["query"] == calls[0]["query"]
    assert [json.loads(p) for p in calls[1]["parameters"][:2]] == [{"note": value},
                                                                    {"email": value}]


# --- names ----------------------------------------------------------------------

@pytest.mark.parametrize("kw,what", [
    ({"op": "delete_rows", "table": 'x"; drop table y; --', "where": [_eq("id", 1)]},
     "table must be a name"),
    ({"op": "delete_rows", "table": "t", "schema": 'public"."x', "where": [_eq("id", 1)]},
     "schema must be a name"),
    ({"op": "delete_rows", "table": "t", "where": [_eq('a" = "a', 1)]},
     "where[0].column must be a name"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a) values (1); --": 1}]},
     "column must be a name"),
    ({"op": "update_rows", "table": "t", "values": {"a = 1, b": 2}, "where": [_eq("id", 1)]},
     "column must be a name"),
    ({"op": "upsert_rows", "table": "t", "rows": [{"id": 1}], "on_conflict": ["id) do"]},
     "on_conflict column must be a name"),
    ({"op": "insert_rows", "table": "1t", "rows": [{"a": 1}]}, "table must be a name"),
    ({"op": "insert_rows", "table": "t" * 64, "rows": [{"a": 1}]}, "table must be a name"),
    ({"op": "insert_rows", "table": "lead s", "rows": [{"a": 1}]}, "table must be a name"),
])
def test_names_outside_letters_digits_underscore_are_refused(calls, kw, what):
    _refused(what, **kw)
    assert calls == []


# --- the filter -------------------------------------------------------------------

@pytest.mark.parametrize("kw,match", [
    ({"op": "delete_rows", "table": "t"}, "where must be a non-empty list"),
    ({"op": "delete_rows", "table": "t", "where": []}, "where must be a non-empty list"),
    ({"op": "update_rows", "table": "t", "values": {"a": 1}}, "where must be a non-empty"),
    ({"op": "update_rows", "table": "t", "values": {"a": 1}, "where": []},
     "where must be a non-empty"),
    ({"op": "delete_rows", "table": "t", "where": [{"column": "a", "op": "like", "value": "x"}]},
     "where[0].op must be one of"),
    ({"op": "delete_rows", "table": "t",
      "where": [{"column": "a", "op": "= 1 or true --", "value": 1}]}, "op must be one of"),
    ({"op": "delete_rows", "table": "t", "where": [{"column": "a", "op": "~", "value": "x"}]},
     "op must be one of"),
    ({"op": "delete_rows", "table": "t", "where": [{"column": "a", "op": "="}]},
     "'=' takes a value"),
    ({"op": "delete_rows", "table": "t",
      "where": [{"column": "a", "op": "is null", "value": 1}]}, "takes no value"),
    ({"op": "delete_rows", "table": "t", "where": [{"column": "a", "op": "in", "value": []}]},
     "'in' takes a non-empty list"),
    ({"op": "delete_rows", "table": "t", "where": [{"column": "a", "op": "in", "value": 3}]},
     "'in' takes a non-empty list"),
    ({"op": "delete_rows", "table": "t",
      "where": [{"column": "a", "op": "=", "value": 1, "sql": "true"}]}, "must be an object"),
    ({"op": "delete_rows", "table": "t", "where": ["id = 1"]}, "must be an object"),
])
def test_filter_refusals(calls, kw, match):
    _refused(match, **kw)
    assert calls == []


# --- other refusals -----------------------------------------------------------------

@pytest.mark.parametrize("kw,match", [
    ({"op": "update_rows", "table": "t", "where": [_eq("id", 1)]}, "values must be"),
    ({"op": "insert_rows", "table": "t", "rows": []}, "needs rows"),
    ({"op": "upsert_rows", "table": "t", "rows": [{"a": 1}]}, "needs on_conflict"),
    ({"op": "upsert_rows", "table": "t", "rows": [{"a": 1}], "on_conflict": ["id"]},
     "every row must carry"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "where": [_eq("a", 1)]},
     "does not use where"),
    ({"op": "delete_rows", "table": "t", "where": [_eq("a", 1)], "values": {"a": 1}},
     "does not use values"),
    ({"op": "execute_sql", "table": "t"}, "op must be one of"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "project_ref": "../x"},
     "project_ref must be"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "project_ref": "abcd1234"},
     "project_ref must be"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "max_affected": 5},
     "does not use max_affected"),
    ({"op": "delete_rows", "table": "t", "where": [_eq("a", 1)], "max_affected": 0},
     "max_affected must be a whole number from 1 to 1000"),
    ({"op": "delete_rows", "table": "t", "where": [_eq("a", 1)], "max_affected": 1001},
     "max_affected must be"),
])
def test_refusals(calls, kw, match):
    _refused(match, **kw)
    assert calls == []


def test_too_many_rows_refused(calls):
    _refused("50 rows per call", op="insert_rows", table="t",
             rows=[{"a": i} for i in range(51)])


def test_no_sql_argument_is_served():
    props = set(_tool().parameters["properties"])
    assert not {"query", "parameters", "match"} & props
    assert props == {"op", "project_ref", "table", "schema", "rows", "on_conflict", "values",
                     "where", "max_affected", "dry_run"}


# --- the connection's reach -----------------------------------------------------

def test_no_project_listed_opens_none(calls, connection):
    connection["projects"] = ""
    _refused("no Supabase project is open to writes", op="delete_rows", table="t",
             where=[_eq("id", 1)])
    assert calls == []


def test_a_project_outside_the_list_is_refused(calls, connection):
    connection["projects"] = f"{REF}, abcdabcdabcdabcdabcd"
    _refused(f"project {OTHER} is not open to writes", project_ref=OTHER,
             op="delete_rows", table="t", where=[_eq("id", 1)])
    assert calls == []
    _act(op="delete_rows", table="t", where=[_eq("id", 1)])
    assert calls[0]["ref"] == REF


@pytest.mark.parametrize("schema", ["auth", "storage", "vault", "pg_catalog", "other"])
def test_a_schema_not_open_is_refused(calls, schema):
    _refused(f"schema '{schema}' is not open", op="insert_rows", schema=schema, table="t",
             rows=[{"a": 1}])
    assert calls == []


@pytest.mark.parametrize("declared", ["crm, auth", "storage", "pg_temp", "information_schema"])
def test_a_reserved_schema_in_the_connection_is_refused(calls, connection, declared):
    connection["schemas"] = declared
    _refused("cannot be opened", op="insert_rows", table="t", rows=[{"a": 1}])
    assert calls == []


def test_schemas_the_connection_opens(calls, connection):
    connection["schemas"] = "crm; billing\nops"
    for schema in ("crm", "billing", "ops", None):
        _act(op="insert_rows", schema=schema, table="t", rows=[{"a": 1}])
    assert [c["query"].split()[2] for c in calls] == [
        '"crm"."t"', '"billing"."t"', '"ops"."t"', '"public"."t"']


# --- dry_run ------------------------------------------------------------------

def test_dry_run_writes_nothing_and_counts_read_only(calls):
    out = _act(op="delete_rows", table="leads", where=[_eq("id", 1)], dry_run=True)
    assert out["dry_run"] is True and out["would_affect"] == 7
    assert out["query"].startswith("WITH w AS (DELETE FROM")
    (c,) = calls
    assert c["read_only"] is True
    assert c["query"].startswith(
        'SELECT pg_catalog.count(*)::pg_catalog.int4 AS n FROM ONLY "public"."leads"')
    assert out["max_affected"] == 50


def test_dry_run_says_when_the_count_is_above_the_cap(calls):
    out = _act(op="delete_rows", table="leads", where=[_eq("id", 1)], dry_run=True)
    assert (out["would_affect"], out["max_affected"], out["would_exceed"]) == (7, 50, False)
    out = _act(op="delete_rows", table="leads", where=[_eq("id", 1)], max_affected=6,
               dry_run=True)
    assert (out["would_affect"], out["max_affected"], out["would_exceed"]) == (7, 6, True)
    out = _act(op="delete_rows", table="leads", where=[_eq("id", 1)], max_affected=7,
               dry_run=True)
    assert out["would_exceed"] is False


def test_dry_run_update_counts_with_its_own_numbering(calls):
    out = _act(op="update_rows", table="leads", values={"a": 1}, where=[_eq("id", 1)],
               dry_run=True)
    (c,) = calls
    assert "$1::pg_catalog.json" in c["query"] and "$2" not in c["query"]
    assert [json.loads(p) for p in c["parameters"]] == [{"id": 1}]
    assert out["parameters"][1] == c["parameters"][0]


def test_dry_run_insert_calls_nothing(calls):
    out = _act(op="insert_rows", table="t", rows=[{"a": 1}], dry_run=True)
    assert out["dry_run"] is True and "would_affect" not in out
    assert calls == []


def test_upstream_sql_error_is_named(monkeypatch, connection):
    from oto.tools.common.errors import UpstreamHTTPError

    def boom(project_ref, query, parameters=None, read_only=False, token=None):
        if "pg_catalog.pg_class" in query:
            return [{"kind": "r", "pk": ["id"]}]
        raise UpstreamHTTPError(400, {"message": 'relation "nope" does not exist'},
                                service="supabase")

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    _refused("does not exist", op="delete_rows", table="nope", where=[_eq("id", 1)])


@pytest.mark.parametrize("body", ["x" * 5000, {"message": "x" * 5000}])
def test_upstream_error_body_is_cut_text_or_json(monkeypatch, connection, body):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.supabase_act import MAX_ERROR_CHARS

    def boom(project_ref, query, parameters=None, read_only=False, token=None):
        if "pg_catalog.pg_class" in query:
            return [{"kind": "r", "pk": ["id"]}]
        raise UpstreamHTTPError(400, body, service="supabase")

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    with pytest.raises(McpError) as e:
        _act(op="insert_rows", table="t", rows=[{"a": 1}])
    assert len(e.value.error.message) <= len("Supabase 400: ") + MAX_ERROR_CHARS
    assert e.value.error.data == {"code": "supabase_http_400"}


# --- the cap on rows touched ----------------------------------------------------

def test_above_the_cap_the_statement_fails_and_says_nothing_was_written(monkeypatch,
                                                                         connection):
    from oto.tools.common.errors import UpstreamHTTPError

    def boom(project_ref, query, parameters=None, read_only=False, token=None):
        if "pg_catalog.pg_class" in query:
            return [{"kind": "r", "pk": ["id"]}]
        raise UpstreamHTTPError(400, {"message": "ERROR: 22P02: invalid input syntax for "
                                      'type integer: "supabase_act: max_affected exceeded, '
                                      'rows: 73"'})

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    with pytest.raises(McpError) as e:
        _act(op="delete_rows", table="leads", where=[_eq("n", 1)], max_affected=10)
    assert "selects 73 rows, above max_affected: nothing was written" in e.value.error.message
    assert e.value.error.data == {"code": "supabase_max_affected"}


def test_the_cap_is_a_parameter_of_the_same_statement(calls):
    _act(op="delete_rows", table="leads", where=[_eq("n", 1), _eq("m", 2)], max_affected=7)
    (c,) = calls
    assert CAP.format(3) in c["query"] and c["parameters"][2] == "7"


# --- the relation read first ------------------------------------------------------

@pytest.mark.parametrize("kind", ["v", "m", "f", "S", "c"])
def test_only_ordinary_and_partitioned_tables(calls, relation, reads, kind):
    relation["kind"] = kind
    _refused("is not a table", op="delete_rows", table="leads", where=[_eq("id", 1)])
    assert calls == [] and reads == [{"read_only": True, "parameters": ["public", "leads"]}]


def test_a_table_not_found_is_refused(calls, monkeypatch):
    monkeypatch.setattr("oto.tools.supabase.client.run_query",
                        lambda *a, **k: [], raising=False)
    _refused("table public.nope not found", op="insert_rows", table="nope", rows=[{"a": 1}])


def test_a_partitioned_table_is_written_without_only(calls, relation):
    relation["kind"] = "p"
    _act(op="delete_rows", table="leads", where=[_eq("id", 1)])
    assert calls[0]["query"].startswith('WITH w AS (DELETE FROM "public"."leads" WHERE ')


@pytest.mark.parametrize("pk", [["Order Id"], ["id", "näme"], ["1id"]])
def test_a_primary_key_name_outside_letters_digits_underscore_is_refused(calls, relation,
                                                                         pk):
    relation["pk"] = pk
    with pytest.raises(McpError) as e:
        _act(op="delete_rows", table="leads", where=[_eq("n", 1)])
    assert "primary key column name not supported" in e.value.error.message
    assert e.value.error.data == {"code": "supabase_primary_key_unsupported"}
    assert calls == []


def test_without_a_primary_key_a_delete_returns_its_filter_columns(calls, relation):
    relation["pk"] = []
    _act(op="delete_rows", table="leads", where=[_eq("email", "e"), _eq("n", 1)])
    assert ' RETURNING "email", "n"), c AS (' in calls[0]["query"]


def test_the_answer_carries_the_key_and_the_columns_written(calls):
    _act(op="update_rows", table="leads", values={"status": "won"}, where=[_eq("email", "e")])
    assert ' RETURNING "id", "status"), c AS (' in calls[0]["query"]
    assert "RETURNING *" not in calls[0]["query"]


# --- system columns -----------------------------------------------------------------

SYSTEM = ["ctid", "xmin", "xmax", "cmin", "cmax", "tableoid"]


@pytest.mark.parametrize("name", SYSTEM + ["CTID"])
@pytest.mark.parametrize("where_", ["where", "values", "rows", "on_conflict"])
def test_system_columns_are_refused(calls, reads, name, where_):
    kw = {"where": dict(op="delete_rows", where=[_eq(name, 1)]),
          "values": dict(op="update_rows", values={name: 1}, where=[_eq("id", 1)]),
          "rows": dict(op="insert_rows", rows=[{name: 1}]),
          "on_conflict": dict(op="upsert_rows", rows=[{"id": 1, name: 1}],
                              on_conflict=[name])}[where_]
    _refused("is a system column, refused", table="leads", **kw)
    assert calls == [] and reads == []


@pytest.mark.parametrize("name", SYSTEM)
def test_a_system_column_is_never_returned(calls, relation, name):
    relation["pk"] = ["id", name]
    _act(op="delete_rows", table="leads", where=[_eq("id", 1)])
    assert f'"{name}"' not in calls[0]["query"]


# --- our gates ----------------------------------------------------------------

def test_the_tool_is_an_act():
    ann = _tool().annotations
    assert ann.read_only_hint is False and ann.destructive_hint is True


def test_read_is_the_default_level_and_covers_no_write():
    from oto_mcp.connectors import access_levels

    d = access_levels.DECLARED["supabase"]
    assert d.default == "read"
    lu, tout = d.closure("read"), d.closure("full")
    assert set(d.tools["supabase_act"]) == {"insert_rows", "upsert_rows", "update_rows",
                                            "delete_rows"}
    for op, scopes in d.tools["supabase_act"].items():
        assert not set(scopes) <= lu, op
        assert set(scopes) <= tout, op
    for tool, decl in d.tools.items():
        if tool != "supabase_act":
            assert set(decl) <= lu, tool


def test_a_call_at_the_read_level_is_refused_by_the_gate(monkeypatch):
    from oto_mcp import access, call_axes
    from oto_mcp.connectors import access_level_gate as gate
    from oto_mcp.connectors import access_levels as al

    monkeypatch.setattr(call_axes, "current_user_sub_from_token", lambda: "sub-x")
    monkeypatch.setattr(access, "current_org", lambda sub: 11)
    monkeypatch.setattr(access, "current_group", lambda sub: None)
    reglage: dict = {}
    monkeypatch.setattr(al, "settings", lambda org, group: reglage)

    async def schema():
        return None

    args = dict(op="delete_rows", project_ref=REF, table="t", where=[_eq("id", 1)])
    with pytest.raises(McpError) as e:
        asyncio.run(gate.require_covered("supabase_act", args, schema))
    data = e.value.error.data
    assert data["code"] == "access_level_denied"
    assert (data["level"], data["tool"], data["op"]) == ("read", "supabase_act", "delete_rows")
    reglage["supabase"] = {"org": "full"}
    asyncio.run(gate.require_covered("supabase_act", args, schema))


def test_errors_are_masked_in_the_log_and_sentry():
    from oto_mcp import calllog, providers, sentry_setup
    from oto_mcp.lectures_sensibles import garde

    assert providers.connector_for_namespace("supabase").erreurs_tues
    for tool in ("supabase_act", "supabase_list_projects", "supabase_query_logs"):
        assert garde.erreur_tue(tool)
    from oto_mcp.tools.supabase_act import _bad

    value = "VALUE-SECRET-456"
    texte = calllog.erreur_journalisable(
        "supabase_act", _bad(f'Supabase 400: duplicate key value "{value}"',
                             "supabase_http_400"))
    assert value not in texte and "supabase_http_400" in texte
    event = {"tags": {"mcp.tool": "supabase_act"},
             "exception": {"values": [{"type": "RuntimeError", "value": value}]},
             "breadcrumbs": {"values": [{"message": value}]}, "extra": {"x": value}}
    sorti = sentry_setup._before_send(event, {})
    assert sorti is not None and value not in repr(sorti)


def test_row_values_leave_masked_in_the_log():
    from oto_mcp.calllog import truncated_args

    secret = "VALUE-SECRET-123"
    logged = repr(truncated_args({
        "op": "update_rows", "project_ref": REF, "table": "t",
        "rows": [{"email": secret}], "values": {"a": secret},
        "where": [{"column": "a", "op": "=", "value": secret}]}, tool="supabase_act"))
    assert secret not in logged
