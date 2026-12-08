"""`apollo_task` — les tâches de l'équipe sur ses contacts (un appel à passer, un
email manuel, une étape LinkedIn). Ce que ces tests figent :

1. **BYO-only sur les trois ops**, lecture comprise : une tâche vit dans l'espace
   de l'équipe qui pose la clé, comme un contact.
2. **Rien n'est décompté sur le quota plateforme** : 0 crédit Apollo.
3. **Chaque op appelle la bonne méthode du client**, avec ce qui a été donné et
   rien d'autre — `task_type` vaut `call` par défaut, la note d'un appel part
   telle quelle (c'est le brief lu par celui qui compose).
4. **Les refus avant tout appel** : op inconnue, arguments requis absents (en
   nommant où les lire), titre sur un `bulk_create` (l'endpoint n'en a pas).
5. **`dry_run` n'appelle aucune méthode d'écriture.**
6. **Le 403 nomme ses deux causes** (clé non Master, forfait) après le message
   d'Apollo ; une autre erreur amont remonte intacte.
7. **Les bornes avant tout appel** : 50 contacts au plus par `bulk_create` (l'outil ne
   sait pas supprimer une tâche), `per_page` 1-100 et `page` 1-500 sur `search`, et
   l'argument de contact de l'AUTRE op refusé plutôt qu'ignoré.

Mock la CLASSE client (jamais `requests`) — cf. `tests/test_apollo_contact.py`.
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from oto_mcp.mcp_errors import McpError


def _mount(monkeypatch, client=None):
    import oto.tools.apollo.client as apollo_client
    from fastmcp import FastMCP
    from oto_mcp import access
    from oto_mcp.tools import apollo as apollo_tool

    client = client or MagicMock()
    calls: list[str] = []

    def _resolve_api_key(provider, *a, **k):
        calls.append("api_key")
        return ("platform-key", True)

    class _RC:
        key = "byo-key"

    def _resolve_credential(provider, want="auto", *a, **k):
        assert want == "byo", "une tâche doit résoudre want=byo, jamais auto"
        calls.append("byo")
        return _RC()

    usage: list[str] = []
    monkeypatch.setattr(access, "resolve_api_key", _resolve_api_key)
    monkeypatch.setattr(access, "resolve_credential", _resolve_credential)
    from _releve import capter_units
    capter_units(monkeypatch, "apollo", lambda p, n: usage.append(p))
    monkeypatch.setattr(apollo_client, "ApolloClient", lambda **kw: client)

    m = FastMCP("t")
    apollo_tool.register(m)
    return asyncio.run(m.get_tool("apollo_task")).fn, calls, client, usage


def _ok_client():
    c = MagicMock()
    c.create_task.return_value = {"task": {"id": "t1"}}
    c.bulk_create_tasks.return_value = {"success": True, "tasks": [{"id": "t1"}, {"id": "t2"}]}
    c.search_tasks.return_value = {"tasks": [
        {"id": "t1", "type": "call", "contact_id": "c1", "note": "Brief",
         "contact": {"id": "c1", "huge": "x" * 500}, "account": {"id": "a1"}}],
        "pagination": {"page": 1}}
    return c


_DUE = "2026-12-08T09:00:00-06:00"


# ----------------------------------------------------------------------
# Surface
# ----------------------------------------------------------------------

def test_apollo_task_is_mounted_on_the_real_registry():
    from fastmcp import FastMCP
    from oto_mcp.tools import register_all
    from oto_mcp.tool_visibility import namespace_of

    m = FastMCP("t")
    register_all(m)
    tools = {t.name: t for t in asyncio.run(m._list_tools())}
    assert "apollo_task" in tools
    assert namespace_of("apollo_task") == "apollo"


def test_the_whole_docstring_reaches_the_model():
    """`Args by op:` et non `Args:`, que FastMCP coupe (cf. test_apollo_contact)."""
    from fastmcp import FastMCP
    from oto_mcp.tools import apollo as apollo_tool

    m = FastMCP("t")
    apollo_tool.register(m)
    desc = asyncio.run(m.get_tool("apollo_task")).description
    assert "Args:" not in desc and "Args by op:" in desc
    for must in ("DOES NOT DEDUPLICATE", "CONTACT ID", "MASTER", "apollo_email_accounts",
                 "`create`:", "`bulk_create`:", "`search`:", "dry_run=True", "note", "full=True"):
        assert must in desc, f"absent de la description : {must}"


def test_client_exposes_the_three_methods_this_tool_calls():
    from oto.tools.apollo.client import ApolloClient
    for meth in ("create_task", "bulk_create_tasks", "search_tasks"):
        assert callable(getattr(ApolloClient, meth, None)), \
            f"ApolloClient.{meth} manquant — bumper le pin oto-core (pyproject)"


# ----------------------------------------------------------------------
# Régime de clé et coût
# ----------------------------------------------------------------------

@pytest.mark.parametrize("kwargs", [
    {"op": "search"},
    {"op": "create", "user_id": "u1", "contact_id": "c1", "due_at": _DUE},
    {"op": "bulk_create", "user_id": "u1", "contact_ids": ["c1", "c2"], "due_at": _DUE},
])
def test_every_op_resolves_byo_only_and_meters_nothing(monkeypatch, kwargs):
    fn, calls, _c, usage = _mount(monkeypatch, _ok_client())
    fn(**kwargs)
    assert calls and set(calls) == {"byo"}
    assert usage == []


# ----------------------------------------------------------------------
# Ce qui part au client
# ----------------------------------------------------------------------

def test_create_sends_a_call_with_its_brief_by_default(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    out = fn(op="create", user_id="u1", contact_id="c1", due_at=_DUE,
             note="Why now: hiring a deductions analyst. Ask how disputes are filed.")
    client.create_task.assert_called_once_with(
        user_id="u1", contact_id="c1", task_type="call", due_at=_DUE,
        note="Why now: hiring a deductions analyst. Ask how disputes are filed.")
    assert out == {"task": {"id": "t1"}}


def test_create_passes_priority_title_and_another_type(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    fn(op="create", user_id="u1", contact_id="c1", due_at=_DUE, task_type="action_item",
       priority="high", title="Send the deck")
    client.create_task.assert_called_once_with(
        user_id="u1", contact_id="c1", task_type="action_item", due_at=_DUE,
        priority="high", title="Send the deck")


def test_bulk_create_sends_the_same_task_for_each_contact(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    fn(op="bulk_create", user_id="u1", contact_ids=["c1", "c2"], due_at=_DUE, priority="low",
       note="Follow-up call")
    client.bulk_create_tasks.assert_called_once_with(
        user_id="u1", contact_ids=["c1", "c2"], task_type="call", due_at=_DUE,
        priority="low", note="Follow-up call")


def test_search_reads_one_page_and_asks_the_count_by_type_only_when_wanted(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    fn(op="search", sort_by_field="task_due_at", per_page=100, page=2)
    client.search_tasks.assert_called_once_with(
        sort_by_field="task_due_at", open_factor_names=None, per_page=100, page=2)
    client.search_tasks.reset_mock()
    fn(op="search", count_by_type=True)
    client.search_tasks.assert_called_once_with(
        sort_by_field=None, open_factor_names=["task_types"], per_page=25, page=1)
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


# ----------------------------------------------------------------------
# Refus avant tout appel
# ----------------------------------------------------------------------

def test_unknown_op_is_refused_before_any_credential_is_resolved(monkeypatch):
    fn, calls, client, _u = _mount(monkeypatch)
    with pytest.raises(McpError, match="unknown op"):
        fn(op="delete")
    assert calls == []


@pytest.mark.parametrize("kwargs, missing", [
    ({"op": "create", "contact_id": "c1", "due_at": _DUE}, "user_id"),
    ({"op": "create", "user_id": "u1", "contact_id": "c1"}, "due_at"),
    ({"op": "create", "user_id": "u1", "due_at": _DUE}, "contact_id"),
    ({"op": "bulk_create", "user_id": "u1", "due_at": _DUE}, "contact_ids"),
])
def test_a_missing_required_argument_is_named_with_where_to_read_it(monkeypatch, kwargs, missing):
    fn, calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError) as e:
        fn(**kwargs)
    message = e.value.error.message
    assert missing in message and "apollo_email_accounts" in message
    assert calls == []
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


def test_a_title_on_bulk_create_is_refused(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="no title"):
        fn(op="bulk_create", user_id="u1", contact_ids=["c1"], due_at=_DUE, title="T")
    client.bulk_create_tasks.assert_not_called()


def test_bulk_create_is_capped_at_fifty_contacts_before_any_call(monkeypatch):
    """L'outil ne sait pas supprimer une tâche : un lot trop gros se défait à la main."""
    fn, calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="at most 50"):
        fn(op="bulk_create", user_id="u1", contact_ids=[f"c{i}" for i in range(51)],
           due_at=_DUE)
    assert calls == []
    client.bulk_create_tasks.assert_not_called()
    fn(op="bulk_create", user_id="u1", contact_ids=[f"c{i}" for i in range(50)], due_at=_DUE)
    client.bulk_create_tasks.assert_called_once()


@pytest.mark.parametrize("kwargs, needle", [
    ({"op": "create", "user_id": "u1", "contact_id": "c1", "contact_ids": ["c2"],
      "due_at": _DUE}, "not `contact_ids`"),
    ({"op": "bulk_create", "user_id": "u1", "contact_id": "c1", "contact_ids": ["c2"],
      "due_at": _DUE}, "not `contact_id`"),
])
def test_the_other_ops_contact_argument_is_refused_not_dropped(monkeypatch, kwargs, needle):
    fn, calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError, match=needle):
        fn(**kwargs)
    assert calls == []
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


@pytest.mark.parametrize("kwargs, needle", [
    ({"per_page": 0}, "per_page"), ({"per_page": 101}, "per_page"),
    ({"page": 0}, "page"), ({"page": 501}, "page"),
])
def test_search_paging_is_bounded_before_any_call(monkeypatch, kwargs, needle):
    """Apollo répond 422 au-delà : l'outil le dit avant d'appeler."""
    fn, calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError, match=needle):
        fn(op="search", **kwargs)
    assert calls == []
    client.search_tasks.assert_not_called()


def test_a_value_the_client_refuses_comes_back_as_a_tool_error(monkeypatch):
    client = _ok_client()
    client.create_task.side_effect = ValueError("due_at required")
    fn, _calls, _c, _u = _mount(monkeypatch, client)
    with pytest.raises(McpError, match="due_at required"):
        fn(op="create", user_id="u1", contact_id="c1", due_at=_DUE)


# ----------------------------------------------------------------------
# dry_run
# ----------------------------------------------------------------------

def test_dry_run_echoes_and_creates_nothing(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    one = fn(op="create", user_id="u1", contact_id="c1", due_at=_DUE, note="Brief", dry_run=True)
    many = fn(op="bulk_create", user_id="u1", contact_ids=["c1", "c2"], due_at=_DUE, dry_run=True)
    assert one["dry_run"] is True and one["payload"]["note"] == "Brief"
    assert many["dry_run"] is True and many["tasks_to_create"] == 2
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


# ----------------------------------------------------------------------
# Erreurs amont
# ----------------------------------------------------------------------

def test_403_names_the_master_key_prerequisite(monkeypatch):
    from oto.tools.apollo.client import ApolloError
    client = _ok_client()
    client.search_tasks.side_effect = ApolloError("Apollo 403 on tasks/search", status_code=403)
    fn, _calls, _c, _u = _mount(monkeypatch, client)
    with pytest.raises(McpError) as e:
        fn(op="search")
    message = e.value.error.message
    # Apollo's own message first (it says which cause), then both ways out: a 403 of
    # plan is not cured by regenerating the key.
    assert message.startswith("Apollo 403 on tasks/search")
    assert "Master" in message and "plan" in message


def test_other_upstream_errors_are_not_swallowed(monkeypatch):
    from oto.tools.apollo.client import ApolloError
    client = _ok_client()
    client.create_task.side_effect = ApolloError("Apollo 422: contact not found", status_code=422)
    fn, _calls, _c, _u = _mount(monkeypatch, client)
    with pytest.raises(ApolloError, match="contact not found"):
        fn(op="create", user_id="u1", contact_id="c1", due_at=_DUE)


def test_search_drops_the_nested_records_unless_full(monkeypatch):
    fn, _calls, _c, _u = _mount(monkeypatch, _ok_client())
    lean = fn(op="search")
    [task] = lean["tasks"]
    assert task["contact_id"] == "c1" and task["note"] == "Brief"
    assert "contact" not in task and "account" not in task
    assert "contact" in lean["projection"]["dropped"]
    whole = fn(op="search", full=True)
    assert whole["tasks"][0]["contact"]["id"] == "c1"
