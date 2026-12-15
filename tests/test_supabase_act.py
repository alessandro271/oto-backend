"""`supabase_act` — the writes on a Supabase project's Postgres (`tools/supabase_act.py`).

What this file locks:
  1. each table op → ONE parameterised statement: identifiers quoted, values as one JSON
     parameter, never spliced into the SQL;
  2. the refusals: an argument the op does not use, no rows, no/empty `match`, upsert
     without its conflict columns, a bad project ref, an identifier that tries to escape;
  3. the connection's reach: only the projects it lists (none listed, none open), only
     `public` and the schemas it opens, for the table ops and `execute_sql` alike;
  4. `execute_sql` goes through the statement check (`_supabase_sql`, its own file
     `test_supabase_sql.py`), and so does the SQL the table ops build; what is sent is
     the checked text (functions qualified by `pg_catalog`), and a `table.column` whose
     column is named like a function of the database is refused after a read-only lookup;
  5. `dry_run` writes nothing (update/delete count read-only);
  6. a Supabase error body is cut, JSON or text;
  7. the gates that are ours: `ACTE`, and the `read` access level — the default — does
     not cover any op; the values leave masked in the log.
The request body itself is tested client-side, in the connectors lib.
"""
import asyncio
import json

import pytest
from oto_mcp.mcp_errors import McpError

REF = "abcdefghijklmnopqrst"
OTHER = "tsrqponmlkjihgfedcba"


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
def functions():
    """The names the database answers to the function-name lookup (none by default)."""
    return []


@pytest.fixture
def lookups(monkeypatch, connection, functions):
    return []


@pytest.fixture
def calls(monkeypatch, connection, functions, lookups):
    """The statements run, the function-name lookups apart (`lookups`)."""
    seen = []

    def fake(project_ref, query, parameters=None, read_only=False, token=None):
        if "pg_catalog.pg_proc" in query:
            asked = json.loads(parameters[0])
            lookups.append({"read_only": read_only, "names": asked})
            return [{"name": n} for n in functions if n in asked]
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


# --- table ops ----------------------------------------------------------------

def test_insert_is_one_statement_with_values_as_one_json_parameter(calls):
    rows = [{"name": "a'); drop table x; --", "n": 1}, {"name": "b", "n": 2}]
    out = _act(op="insert_rows", table="leads", rows=rows)
    assert out == {"op": "insert_rows", "count": 1, "rows": [{"id": 1}]}
    (c,) = calls
    assert c["query"] == ('INSERT INTO "public"."leads" ("name", "n") SELECT "name", "n" FROM '
                          'pg_catalog.json_populate_recordset(NULL::"public"."leads", $1::json) '
                          'RETURNING *')
    assert json.loads(c["parameters"][0]) == rows
    assert "drop table" not in c["query"]
    assert (c["ref"], c["token"], c["read_only"]) == (REF, "sbp_x", False)


def test_upsert_updates_the_non_key_columns(calls):
    _act(op="upsert_rows", table="leads", schema="crm", rows=[{"email": "e", "n": 1}],
         on_conflict=["email"])
    assert calls[0]["query"].endswith(
        'ON CONFLICT ("email") DO UPDATE SET "n" = EXCLUDED."n" RETURNING *')
    assert '"crm"."leads"' in calls[0]["query"]


def test_upsert_with_only_keys_does_nothing_on_conflict(calls):
    _act(op="upsert_rows", table="t", rows=[{"id": 1}], on_conflict=["id"])
    assert 'ON CONFLICT ("id") DO NOTHING' in calls[0]["query"]


def test_update_filters_on_match_and_null_is_is_null(calls):
    _act(op="update_rows", table="leads", values={"status": "won"},
         match={"id": 42, "deleted_at": None})
    q = calls[0]["query"]
    assert q.startswith('UPDATE "public"."leads" AS _t SET "status" = _v."status" FROM ')
    assert 'WHERE _t."id" = _m."id" AND _t."deleted_at" IS NULL RETURNING _t.*' in q
    assert [json.loads(p) for p in calls[0]["parameters"]] == [
        {"status": "won"}, {"id": 42, "deleted_at": None}]


def test_delete_answer_is_capped_but_counted(calls):
    out = _act(op="delete_rows", table="leads", match={"id": 1})
    assert calls[0]["query"].startswith('DELETE FROM "public"."leads" AS _t USING ')
    assert out["count"] == 60 and len(out["rows"]) == 50 and out["rows_truncated"] is True


def test_identifiers_are_quoted_not_spliced(calls):
    _act(op="delete_rows", table='x"; drop table y; --', match={'a"b': 1})
    q = calls[0]["query"]
    assert '"x""; drop table y; --"' in q and '"a""b"' in q


def test_the_built_sql_goes_through_the_statement_check(calls, monkeypatch):
    from oto_mcp.tools import _supabase_sql

    seen = []
    real = _supabase_sql.check
    monkeypatch.setattr(_supabase_sql, "check", lambda q, s: seen.append(q) or real(q, s))
    _act(op="update_rows", table="leads", values={"a": 1}, match={"id": 1}, dry_run=True)
    assert [q.split()[0] for q in seen] == ["SELECT", "UPDATE"]


# --- refusals -----------------------------------------------------------------

@pytest.mark.parametrize("kw,match", [
    ({"op": "delete_rows", "table": "t"}, "match must be a non-empty object"),
    ({"op": "delete_rows", "table": "t", "match": {}}, "match must be a non-empty object"),
    ({"op": "update_rows", "table": "t", "values": {"a": 1}}, "match must be"),
    ({"op": "update_rows", "table": "t", "match": {"id": 1}}, "values must be"),
    ({"op": "insert_rows", "table": "t", "rows": []}, "needs rows"),
    ({"op": "insert_rows", "rows": [{"a": 1}]}, "table must be"),
    ({"op": "upsert_rows", "table": "t", "rows": [{"a": 1}]}, "needs on_conflict"),
    ({"op": "upsert_rows", "table": "t", "rows": [{"a": 1}], "on_conflict": ["id"]},
     "every row must carry"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "match": {"a": 1}},
     "does not use match"),
    ({"op": "execute_sql", "query": "select 1", "table": "t"}, "does not use table"),
    ({"op": "insert_rows", "table": "t", "rows": [{"a": 1}], "project_ref": "../x"},
     "project_ref must be"),
])
def test_refusals(calls, kw, match):
    _refused(match, **kw)
    assert calls == []


def test_too_many_rows_refused(calls):
    _refused("50 rows per call", op="insert_rows", table="t",
             rows=[{"a": i} for i in range(51)])


# --- the connection's reach -----------------------------------------------------

def test_no_project_listed_opens_none(calls, connection):
    connection["projects"] = ""
    _refused("no Supabase project is open to writes", op="delete_rows", table="t",
             match={"id": 1})
    assert calls == []


def test_a_project_outside_the_list_is_refused(calls, connection):
    connection["projects"] = f"{REF}, abcdabcdabcdabcdabcd"
    _refused(f"project {OTHER} is not open to writes", project_ref=OTHER,
             op="execute_sql", query="select 1")
    assert calls == []
    _act(op="execute_sql", query="select 1")
    assert calls[0]["ref"] == REF


@pytest.mark.parametrize("schema", ["auth", "storage", "other"])
def test_a_table_op_in_a_schema_not_open_is_refused(calls, schema):
    _refused(f"schema '{schema}' is not open", op="insert_rows", schema=schema, table="t",
             rows=[{"a": 1}])
    assert calls == []


def test_a_reserved_schema_in_the_connection_is_refused(calls, connection):
    connection["schemas"] = "crm, auth"
    _refused("cannot be opened", op="execute_sql", query="select 1")
    assert calls == []


def test_a_query_in_a_schema_not_open_is_refused(calls):
    _refused("schema auth, which is not open", op="execute_sql",
             query="select id from auth.users where true")
    assert calls == []


# --- execute_sql --------------------------------------------------------------

@pytest.mark.parametrize("q", [
    "update public.leads set n = $1 where id = $2;",
    "delete from crm.leads where id = 1 -- ; truncate",
    "insert into public.t (a) values ('x; delete from y')",
    "select count(*) from public.leads where created_at > now() - interval '7 days'",
])
def test_execute_sql_accepts_one_row_statement(calls, q):
    from oto_mcp.tools._supabase_sql import check, schemas_open

    _act(op="execute_sql", query=q, parameters=[1, 2])
    assert calls[0]["query"] == check(q, schemas_open("crm")).sql
    assert calls[0]["parameters"] == [1, 2]


def test_execute_sql_sends_functions_qualified(calls):
    _act(op="execute_sql", query="select lower(email) from public.leads where id = $1",
         parameters=[1])
    assert calls[0]["query"] == ("select pg_catalog.lower(email) from public.leads "
                                 "where id = $1")


def test_a_table_column_named_like_a_function_is_refused(calls, lookups, functions):
    functions.append("score")
    _refused("score: also the name of a function", op="execute_sql",
             query="select l.score from public.leads l where l.id = 1")
    assert calls == []
    assert lookups == [{"read_only": True, "names": ["id", "score"]}]


def test_unqualified_columns_need_no_lookup(calls, lookups):
    _act(op="execute_sql", query="select score from public.leads where id = 1")
    assert lookups == [] and len(calls) == 1


def test_table_ops_look_up_their_qualified_columns(calls, lookups, functions):
    _act(op="update_rows", table="leads", values={"status": "won"}, match={"id": 1})
    assert lookups[0]["names"] == ["id", "status"] and len(calls) == 1
    functions.append("status")
    _refused("status: also the name of a function", op="delete_rows", table="leads",
             match={"status": "x"})


@pytest.mark.parametrize("q,match", [
    ("alter table public.leads add column score int", "not ALTER TABLE"),
    ("delete from public.leads", "DELETE without WHERE"),
    ("UPDATE public.leads SET n = 0", "UPDATE without WHERE"),
    ("truncate public.leads", "not TRUNCATE"),
    ("select 1; delete from public.t where true", "ONE statement"),
    ("insert into public.t values ('x)", "not a valid Postgres statement"),
    ("  ;  ", "no statement"),
])
def test_execute_sql_refusals(calls, q, match):
    _refused(match, op="execute_sql", query=q)
    assert calls == []


def test_execute_sql_needs_a_query(calls):
    _refused("needs query", op="execute_sql")
    assert calls == []


# --- dry_run ------------------------------------------------------------------

def test_dry_run_writes_nothing_and_counts_read_only(calls):
    out = _act(op="delete_rows", table="leads", match={"id": 1}, dry_run=True)
    assert out["dry_run"] is True and out["would_affect"] == 7
    assert out["query"].startswith("DELETE FROM")
    (c,) = calls
    assert c["read_only"] is True and c["query"].startswith("SELECT pg_catalog.count(*)")


def test_dry_run_insert_calls_nothing(calls):
    out = _act(op="insert_rows", table="t", rows=[{"a": 1}], dry_run=True)
    assert out["dry_run"] is True and "would_affect" not in out
    assert calls == []


def test_upstream_sql_error_is_named(monkeypatch, connection):
    from oto.tools.common.errors import UpstreamHTTPError

    def boom(*a, **k):
        raise UpstreamHTTPError(400, {"message": 'relation "nope" does not exist'},
                                service="supabase")

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    _refused("does not exist", op="execute_sql", query="select * from public.nope")


@pytest.mark.parametrize("body", ["x" * 5000, {"message": "x" * 5000}])
def test_upstream_error_body_is_cut_text_or_json(monkeypatch, connection, body):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.supabase_act import MAX_ERROR_CHARS

    def boom(*a, **k):
        raise UpstreamHTTPError(400, body, service="supabase")

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    with pytest.raises(McpError) as e:
        _act(op="execute_sql", query="select 1")
    assert len(e.value.error.message) <= len("Supabase 400: ") + MAX_ERROR_CHARS


# --- our gates ----------------------------------------------------------------

def test_the_tool_is_an_act():
    ann = _tool().annotations
    assert ann.read_only_hint is False and ann.destructive_hint is True


def test_read_is_the_default_level_and_covers_no_write():
    from oto_mcp.connectors import access_levels

    d = access_levels.DECLARED["supabase"]
    assert d.default == "read"
    lu, tout = d.closure("read"), d.closure("full")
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

    args = dict(op="delete_rows", project_ref=REF, table="t", match={"id": 1})
    with pytest.raises(McpError) as e:
        asyncio.run(gate.require_covered("supabase_act", args, schema))
    data = e.value.error.data
    assert data["code"] == "access_level_denied"
    assert (data["level"], data["tool"], data["op"]) == ("read", "supabase_act", "delete_rows")
    reglage["supabase"] = {"org": "full"}
    asyncio.run(gate.require_covered("supabase_act", args, schema))


def test_row_values_leave_masked_in_the_log():
    from oto_mcp.calllog import truncated_args

    secret = "VALUE-SECRET-123"
    logged = repr(truncated_args({
        "op": "insert_rows", "project_ref": REF, "table": "t",
        "rows": [{"email": secret}], "values": {"a": secret}, "match": {"a": secret},
        "parameters": [secret]}, tool="supabase_act"))
    assert secret not in logged
