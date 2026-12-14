"""`supabase_act` — the writes on a Supabase project's Postgres (`tools/supabase_act.py`).

What this file locks:
  1. each table op → ONE parameterised statement: identifiers quoted, values as one JSON
     parameter, never spliced into the SQL;
  2. the refusals: an argument the op does not use, no rows, no/empty `match`, upsert
     without its conflict columns, a bad project ref, an identifier that tries to escape;
  3. `execute_sql`: one statement, UPDATE/DELETE without WHERE and TRUNCATE refused —
     the scanner reads past strings, dollar-quotes and comments;
  4. `dry_run` writes nothing (update/delete count read-only);
  5. the gates that are ours: `ACTE`, and the `read` access level — the default — does
     not cover any op; the values leave masked in the log.
The request body itself is tested client-side, in the connectors lib.
"""
import asyncio
import json

import pytest
from oto_mcp.mcp_errors import McpError

REF = "abcdefghijklmnopqrst"


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake(project_ref, query, parameters=None, read_only=False, token=None):
        seen.append({"ref": project_ref, "query": query, "parameters": parameters,
                     "read_only": read_only, "token": token})
        if read_only:
            return [{"n": 7}]
        return [{"id": i} for i in range(60)] if "DELETE" in query else [{"id": 1}]

    # `raising=False`: the shared venv may carry a lib tag older than `run_query`.
    monkeypatch.setattr("oto.tools.supabase.client.run_query", fake, raising=False)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key", lambda service: ("sbp_x", None))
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
                          'json_populate_recordset(NULL::"public"."leads", $1::json) RETURNING *')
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
    _refused("1000 rows per call", op="insert_rows", table="t",
             rows=[{"a": i} for i in range(1001)])


# --- execute_sql --------------------------------------------------------------

@pytest.mark.parametrize("q", [
    "alter table leads add column score int",
    "update leads set n = $1 where id = $2;",
    "delete from leads where id = 1 -- ; truncate",
    "insert into t (a) values ('x; delete from y')",
    "select $tag$ ; update t set a=1 $tag$",
    "with d as (delete from t where id = 1 returning *) select count(*) from d",
])
def test_execute_sql_accepts_one_filtered_statement(calls, q):
    _act(op="execute_sql", query=q, parameters=[1, 2])
    assert calls[0]["query"] == q and calls[0]["parameters"] == [1, 2]


@pytest.mark.parametrize("q,match", [
    ("delete from leads", "DELETE without WHERE"),
    ("UPDATE leads SET n = 0", "UPDATE without WHERE"),
    ("update t set a = 'where'", "UPDATE without WHERE"),
    ("truncate leads", "TRUNCATE is refused"),
    ("select 1; delete from t where true", "ONE statement"),
    ("insert into t values ('x)", "unterminated"),
    ("  ;  ", "no statement"),
])
def test_execute_sql_refusals(calls, q, match):
    _refused(match, op="execute_sql", query=q)
    assert calls == []


# --- dry_run ------------------------------------------------------------------

def test_dry_run_writes_nothing_and_counts_read_only(calls):
    out = _act(op="delete_rows", table="leads", match={"id": 1}, dry_run=True)
    assert out["dry_run"] is True and out["would_affect"] == 7
    assert out["query"].startswith("DELETE FROM")
    (c,) = calls
    assert c["read_only"] is True and c["query"].startswith("SELECT count(*)")


def test_dry_run_insert_calls_nothing(calls):
    out = _act(op="insert_rows", table="t", rows=[{"a": 1}], dry_run=True)
    assert out["dry_run"] is True and "would_affect" not in out
    assert calls == []


def test_upstream_sql_error_is_named(monkeypatch):
    from oto.tools.common.errors import UpstreamHTTPError

    def boom(*a, **k):
        raise UpstreamHTTPError(400, {"message": 'relation "nope" does not exist'},
                                service="supabase")

    monkeypatch.setattr("oto.tools.supabase.client.run_query", boom, raising=False)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key", lambda service: ("sbp_x", None))
    _refused("does not exist", op="execute_sql", query="select * from nope")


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
