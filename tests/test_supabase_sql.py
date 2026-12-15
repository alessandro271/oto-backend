"""`_supabase_sql.check` — which statements `supabase_act` sends, judged on the parse tree.

Rule of 15/12/2026: the tool writes rows; the structure and the rights of the database
stay out of reach. Each case below names a statement and the refusal it gets, or says it
passes. The open schemas are `public` and `crm`, as a connection opening `crm` gives.
"""
from __future__ import annotations

import pytest

from oto_mcp.tools._supabase_sql import (FUNCTIONS, RESERVED_SCHEMAS, Refused, check, names,
                                         schemas_open)

OPEN = schemas_open("crm")


def _refused(query: str, expected: str) -> None:
    with pytest.raises(Refused) as e:
        check(query, OPEN)
    assert expected in str(e.value), str(e.value)


# --- passes -------------------------------------------------------------------

@pytest.mark.parametrize("q", [
    "select * from public.leads where id = $1",
    "select id, lower(email), count(*) over () from crm.contacts order by 1 limit 10",
    "insert into public.leads (email, n) values ($1, $2) returning *",
    "insert into public.leads (email) select email from crm.contacts where n > 0",
    "insert into public.leads (id, n) values (1, 2) on conflict (id) do update set n = excluded.n",
    "update public.leads set n = n + 1, updated_at = now() where id = $1",
    "update public.leads set status = 'lost' where true",
    "delete from crm.contacts where created_at < now() - interval '90 days'",
    "delete from public.leads l using crm.contacts c where l.email = c.email",
    "with r as (select id from public.leads where n > 1) "
    "update public.leads l set n = 0 from r where l.id = r.id",
    "with recursive s as (select 1 as x union all select x + 1 from s where x < 3) "
    "select * from s",
    "select extract(year from created_at), date_trunc('month', created_at), "
    "coalesce(a, b), trim(both from name), position('a' in name) from public.leads",
    "select (data->>'k')::int, jsonb_build_object('a', 1), $1::uuid, null::public.leads "
    "from public.leads",
    "select * from public.leads where email ilike '%@x.fr' and id in (select id from crm.ids)",
    "select pg_catalog.lower(name) from public.leads",
    "select 1",
    "values (1, 2)",
])
def test_row_statements_pass(q):
    check(q, OPEN)


# --- one statement, of a row type ----------------------------------------------

@pytest.mark.parametrize("q,expected", [
    ("create table public.t (id int)", "not CREATE"),
    ("alter table public.leads add column score int", "not ALTER TABLE"),
    ("drop table public.leads", "not DROP"),
    ("create index on public.leads (email)", "not INDEX"),
    ("truncate public.leads", "not TRUNCATE"),
    ("grant select on public.leads to anon", "not GRANT"),
    ("revoke all on public.leads from authenticated", "not GRANT"),
    ("alter role authenticated bypassrls", "not ALTER ROLE"),
    ("create role r login", "not CREATE ROLE"),
    ("set role postgres", "not VARIABLE SET"),
    ("create table public.c as select * from public.leads", "not CREATE TABLE AS"),
    ("copy public.leads to stdout", "not COPY"),
    ("explain analyze delete from public.leads where true", "not EXPLAIN"),
    ("call public.p()", "not CALL"),
    ("do $$ begin null; end $$", "not DO"),
    ("merge into public.leads t using crm.c s on t.id = s.id when matched then delete",
     "not MERGE"),
    ("comment on table public.leads is 'x'", "not COMMENT"),
])
def test_other_statement_types_are_refused(q, expected):
    _refused(q, expected)


@pytest.mark.parametrize("q", [
    "select 1; select 2",
    "update public.leads set n = 1 where id = 1; drop table public.leads",
    "select 1;; select 2",
])
def test_one_statement_per_call(q):
    _refused(q, "ONE statement per call")


@pytest.mark.parametrize("q,expected", [
    ("", "empty"),
    ("  -- nothing\n", "no statement"),
    ("select (", "not a valid Postgres statement"),
    ("insert into public.t values ('x)", "not a valid Postgres statement"),
])
def test_empty_or_unparsable(q, expected):
    _refused(q, expected)


# --- the whole tree -------------------------------------------------------------

@pytest.mark.parametrize("q,expected", [
    ("with d as (delete from public.leads where true returning *) select * from d",
     "holds a DELETE"),
    ("with u as (update public.leads set n = 0 where true returning id) select 1",
     "holds a UPDATE"),
    ("with i as (insert into public.leads (id) values (1) returning id) "
     "delete from public.leads where id in (select id from i)", "holds a INSERT"),
    ("select * from (select 1) s, lateral (with d as (delete from public.t where true "
     "returning *) select * from d) x", "holds a DELETE"),
])
def test_a_cte_or_subquery_only_reads(q, expected):
    _refused(q, expected)


@pytest.mark.parametrize("q", [
    "select * into public.copy from public.leads",
    "select * into temporary t from public.leads",
])
def test_select_into_is_refused(q):
    _refused(q, "SELECT INTO creates a table")


def test_row_locks_are_refused():
    _refused("select * from public.leads where id = 1 for update", "row locks")


@pytest.mark.parametrize("q,verb", [
    ("update public.leads set n = 0", "UPDATE"),
    ("delete from public.leads", "DELETE"),
    ("delete from public.leads -- where id = 1", "DELETE"),
    ("update public.leads set note = 'where id = 1'", "UPDATE"),
])
def test_update_and_delete_need_a_where(q, verb):
    _refused(q, f"{verb} without WHERE")


# --- schemas --------------------------------------------------------------------

@pytest.mark.parametrize("q,expected", [
    ("select * from auth.users", "schema auth"),
    ("update storage.objects set name = 'x' where true", "schema storage"),
    ("insert into vault.secrets (secret) values ('x')", "schema vault"),
    ("select * from pg_catalog.pg_authid", "schema pg_catalog"),
    ("select * from information_schema.tables", "schema information_schema"),
    ("select * from public.leads l join auth.users u on u.id = l.user_id",
     "schema auth"),
    ("select * from public.leads where id in (select id from auth.users)", "schema auth"),
    ("select null::auth.users", "type auth.users"),
    ("select * from otherdb.public.leads", "without the database"),
])
def test_only_open_schemas(q, expected):
    _refused(q, expected)


@pytest.mark.parametrize("q", [
    "select * from leads",
    "select * from pg_authid",
    "delete from leads where id = 1",
    # a CTE named later in the same WITH is not visible to an earlier one
    "with a as (select * from pg_authid), pg_authid as (select 1) select * from a",
    # the table written is never a CTE
    "with leads as (select 1) update leads set n = 0 where true",
    "with leads as (select 1) insert into leads (n) values (1)",
    "with leads as (select 1) delete from leads where true",
])
def test_a_table_is_qualified_unless_it_names_a_visible_cte(q):
    _refused(q, "qualify it with its schema")


def test_schemas_open_from_the_connection():
    assert schemas_open(None) == {"public"}
    assert schemas_open("") == {"public"}
    assert schemas_open("crm, billing;ops\nlog") == {"public", "crm", "billing", "ops", "log"}


@pytest.mark.parametrize("declared", ["auth", "crm, storage", "pg_temp", "extensions",
                                      "information_schema"])
def test_reserved_schemas_cannot_be_opened(declared):
    with pytest.raises(Refused) as e:
        schemas_open(declared)
    assert "cannot be opened" in str(e.value)


def test_the_reserved_list_holds_the_supabase_schemas():
    assert {"auth", "storage", "vault", "realtime", "extensions", "supabase_functions",
            "net", "graphql"} <= RESERVED_SCHEMAS


# --- functions ------------------------------------------------------------------

@pytest.mark.parametrize("q,fn", [
    ("select pg_sleep(1)", "pg_sleep"),
    ("select nextval('public.s')", "nextval"),
    ("select setval('public.s', 1)", "setval"),
    ("select set_config('role', 'x', false)", "set_config"),
    ("select current_setting('x')", "current_setting"),
    ("select pg_read_file('x')", "pg_read_file"),
    ("select public.do_something()", "public.do_something"),
    ("select crm.f(1)", "crm.f"),
    ("select * from public.leads where public.f(id)", "public.f"),
    ("insert into public.leads (id) select g from generate_series(1, 2) g "
     "where pg_notify('c', 'x') is null", "pg_notify"),
    ("select * from dblink('x', 'select 1') as t(a int)", "dblink"),
    ("select lo_import('/x')", "lo_import"),
    ("select pg_advisory_lock(1)", "pg_advisory_lock"),
    ("update public.leads set n = net.http_get('x') where true", "net.http_get"),
])
def test_functions_outside_the_list_are_refused(q, fn):
    _refused(q, f"function {fn} is not among")


def test_an_operator_from_another_schema_is_refused():
    _refused("select * from public.leads where a operator(public.===) b",
             "operator public.===")


def test_the_function_list_holds_no_side_effect_function():
    assert not {"nextval", "setval", "pg_sleep", "set_config", "pg_notify", "dblink",
                "lo_import", "pg_read_file", "pg_terminate_backend"} & FUNCTIONS


def test_names_splits_on_commas_semicolons_and_blanks():
    assert names(" a, b ;c\nd ") == ["a", "b", "c", "d"]
    assert names(None) == [] and names("") == [] and names(["a", " b "]) == ["a", "b"]
