"""`run_finish` refuse un `run_id` que `run_start` n'a jamais ouvert.

Il répondait `ok` à N'IMPORTE QUELLE chaîne : une ligne `run_finish` au journal sous
l'identifiant inventé, rien de libéré, et l'issue posée sur le travail hébergé — un run
que personne n'a ouvert pouvait fixer l'issue d'un travail. La face REST le refusait
déjà (`run_thread._clore`, 404 `run_not_found`) ; la face MCP dit désormais la même
chose, avec le même code.

Ce qui reste permis, et qu'on éprouve aussi :
- un run ouvert dans une AUTRE session (pile vide ici) : l'index ou le fait d'ouverture
  le connaissent ;
- un id qui TIENT une ligne sans avoir été ouvert : `run_finish` est le chemin qui la
  rend ;
- une base illisible : la clôture ne dépend jamais de l'index, elle passe.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest


class _Session:
    """L'état de session FastMCP, réduit à ce que lisent les verbes de run."""

    def __init__(self):
        self._state: dict = {}

    async def get_state(self, key):
        return self._state.get(key)

    async def set_state(self, key, value):
        self._state[key] = value


_OUTILS: dict = {}


def _outil(nom: str):
    """Ce que charge le BOOT (`register_all`), pas un module seul."""
    if not _OUTILS:
        from fastmcp import FastMCP

        from oto_mcp.tools import register_all
        m = FastMCP("t-run-inconnu")
        register_all(m)
        for n in ("run_start", "run_finish"):
            _OUTILS[n] = asyncio.run(m.get_tool(n)).fn
    return _OUTILS[nom]


def test_un_run_jamais_ouvert_est_refuse_et_rien_n_est_clos(live, monkeypatch):
    from oto_mcp.mcp_errors import McpError
    from oto_mcp.tools import guide_run
    notes = []

    async def _noter(outcome, note):
        notes.append(outcome)
    monkeypatch.setattr(guide_run, "_noter_sur_le_travail", _noter)

    with pytest.raises(McpError) as e:
        asyncio.run(_outil("run_finish")(_Session(), run_id=uuid.uuid4().hex,
                                         outcome="done"))
    assert e.value.error.data["code"] == "run_not_found"
    assert notes == [], "aucune issue posée sur le travail pour un run inventé"


def test_un_run_ouvert_dans_une_autre_session_se_clot(live):
    """La pile de session est vide ici (session renouvelée) : l'index le connaît."""
    ouvert = asyncio.run(_outil("run_start")(_Session(), label="test"))
    out = asyncio.run(_outil("run_finish")(_Session(), run_id=ouvert["run_id"],
                                           outcome="done"))
    assert out["ok"] is True and out["was_open"] is False


def test_un_run_dont_l_index_a_rate_se_clot_par_son_fait_d_ouverture(live):
    """L'index est posé best-effort : le FAIT `run_start` au journal suffit."""
    from oto_mcp.db._conn import _connect
    run_id = uuid.uuid4().hex
    with _connect() as conn:
        conn.execute("INSERT INTO tool_calls (tool, run_id) VALUES ('run_start', %s)",
                     (run_id,))
        assert conn.execute("SELECT 1 FROM runs WHERE run_id = %s",
                            (run_id,)).fetchone() is None
    out = asyncio.run(_outil("run_finish")(_Session(), run_id=run_id, outcome="done"))
    assert out["ok"] is True


def test_un_run_qui_tient_une_ligne_se_clot_et_la_rend(live):
    """`data_claim_next` exige un `_run_id`, pas un run OUVERT : une ligne peut être
    tenue sous un id que `run_start` n'a jamais rendu. `run_finish` est le chemin qui la
    rend (#317, #613) — le refuser la laisserait réservée jusqu'à l'échéance."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    run_id = uuid.uuid4().hex
    ns_id = db.create_datastore("user", "sub-run-inconnu", "file-" + uuid.uuid4().hex[:6])
    db.datastore_insert_row(ns_id, "r0", {"statut": "a_faire"})
    with _connect() as conn:
        conn.execute("UPDATE datastore_rows SET claimed_by = 'w', claimed_run = %s, "
                     "claimed_until = NOW() + interval '1 hour' "
                     "WHERE ns_id = %s AND row_id = 'r0'", (run_id, ns_id))
    out = asyncio.run(_outil("run_finish")(_Session(), run_id=run_id, outcome="done"))
    assert out["ok"] is True and out["rows_released"] == 1


def test_une_base_illisible_laisse_passer_la_cloture(live, monkeypatch):
    from oto_mcp import db

    def _panne(run_id):
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(db, "run_connu", _panne)
    out = asyncio.run(_outil("run_finish")(_Session(), run_id=uuid.uuid4().hex,
                                           outcome="done"))
    assert out["ok"] is True
