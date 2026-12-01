"""Nextmotion — servi sans conservation : le résultat d'un outil du connecteur atteint son
appelant et n'est pas gardé ensuite (R52, chantier 2).

Ce que ce fichier verrouille :
- chaque outil servi est classé : hors du mode (les agrégats nommés un par un dans `sauf`)
  ou dedans ; un outil d'un autre connecteur n'y est pas ;
- le fil d'un run garde l'appel et remplace le résultat par un marqueur, en appel direct
  comme via `oto_call` (la cible se lit dans le tour assistant qui précède), échec
  compris ; un outil hors du mode garde son résultat ;
- l'agent intégré travaille, le temps de la requête, avec ce qu'on lui a servi ; ce qui
  s'écrit en base porte le marqueur dès le pas qui a reçu le résultat (la conversation de
  Slack est la même ligne), et la compaction ne relit que des marqueurs ;
- `via=<outil du mode>` est refusé, et l'écriture refusée ne laisse aucun argument en
  clair au journal ; une recette qui l'appelle est refusée à la publication, à
  l'exécution (publiée avant, sans rien citer) et depuis une recette-code ;
- `search`, `data` et `patient_id` passent au journal d'appels en empreinte ;
- un refus de Nextmotion ne cite jamais le corps de sa réponse : statut et codes.

Toutes les valeurs sont factices.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from oto_mcp.mcp_errors import McpError

NOM = "Jeanne Exemple"
RELEVE = pathlib.Path(__file__).resolve().parent / "surface_outils.txt"
#: Les agrégats hors du mode, tels que décidés : la liste ne s'élargit pas sans le dire.
HORS_DU_MODE = {"nextmotion_statistics", "nextmotion_catalog", "nextmotion_product",
                "nextmotion_clinic", "nextmotion_practitioner", "nextmotion_setting"}


def _outils_servis():
    lignes = RELEVE.read_text(encoding="utf-8").splitlines()
    return sorted(l.split("\t")[0] for l in lignes if l.startswith("nextmotion_"))


# ── classement ──────────────────────────────────────────────────────────────────

def test_every_served_tool_is_classified():
    from oto_mcp import providers
    from oto_mcp.lectures_sensibles import garde

    servis = _outils_servis()
    con = providers.connector_for_namespace("nextmotion")
    assert con.sans_conservation and con.conserves == HORS_DU_MODE
    assert con.args_empreintes == {"search", "data", "patient_id"}
    assert HORS_DU_MODE <= set(servis)
    dans = {o for o in servis if garde.sans_conservation(o)}
    assert dans == set(servis) - HORS_DU_MODE
    assert {"nextmotion_patient", "nextmotion_dossier", "nextmotion_patient_stats",
            "nextmotion_patient_demographics", "nextmotion_lead"} <= dans


@pytest.mark.parametrize("outil", ["serper_search", "hunter_email", "data_rows", "", None])
def test_another_tool_is_not_in_the_mode(outil):
    from oto_mcp.lectures_sensibles import garde

    assert not garde.sans_conservation(outil)
    assert garde.args_sans_conservation(outil) == frozenset()


# ── le fil d'un run ─────────────────────────────────────────────────────────────

def _tool_use(i, nom, **entree):
    return {"type": "tool_use", "id": i, "name": f"mcp__oto__{nom}", "input": entree}


def _tool_result(i, texte, erreur=False):
    return {"type": "tool_result", "tool_use_id": i, "is_error": erreur,
            "content": [{"type": "text", "text": texte}]}


@pytest.fixture
def fil(monkeypatch):
    from oto_mcp.capabilities import run_thread as RT

    etat = {"assistant": [], "apposes": []}
    monkeypatch.setattr(RT.db, "get_run_head", lambda run_id: {"sub": "w", "org_id": 1})
    monkeypatch.setattr(RT.roles, "is_org_admin", lambda sub, org: False)
    monkeypatch.setattr(RT.db, "derniers_bruts",
                        lambda run_id, role, limit=20: list(reversed(etat["assistant"])))
    monkeypatch.setattr(RT.db, "append_run_message",
                        lambda run_id, role, content, raw=None:
                        (etat["apposes"].append(raw), {"seq": 1})[1])

    def apposer(appels, brut):
        from oto_mcp.capabilities._types import ResolvedCtx
        RT._thread(ResolvedCtx(sub="w", org_id=1), RT.ThreadInput(
            op="append", run_id="run-A", role="tool",
            content={"tool_calls": appels}, provider_raw=brut))
        return etat["apposes"][-1]

    etat["apposer"] = apposer
    return etat


def test_run_thread_keeps_the_call_not_the_result(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_lead", search=NOM),
        _tool_use("t2", "serper_search", q="x")]})
    brut = {"role": "user", "content": [_tool_result("t1", NOM),
                                        _tool_result("t2", "libre")]}
    garde = fil["apposer"]([{"name": "nextmotion_lead", "ok": True},
                            {"name": "serper_search", "ok": True}], brut)
    from oto_mcp.lectures_sensibles.resultats import MARQUEUR
    assert NOM not in repr(garde)
    assert garde["content"][0]["content"].startswith(MARQUEUR)
    assert "characters served" in garde["content"][0]["content"]
    assert garde["content"][0]["tool_use_id"] == "t1"
    assert "libre" in repr(garde["content"][1])


def test_run_thread_strips_a_failed_call_too(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_quote", patient_id=7)]})
    garde = fil["apposer"]([{"name": "nextmotion_quote", "ok": False}],
                           {"role": "user", "content": [_tool_result("t1", NOM, True)]})
    assert NOM not in repr(garde)


def test_run_thread_reads_the_target_of_oto_call(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "oto_call", name="nextmotion_patient_stats", arguments={})]})
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t2", "oto_call", name="nextmotion_statistics", arguments={})]})
    brut = {"role": "user", "content": [_tool_result("t1", NOM),
                                        _tool_result("t2", "agrégat")]}
    garde = fil["apposer"]([{"name": "oto_call", "ok": True},
                            {"name": "oto_call", "ok": True}], brut)
    assert NOM not in repr(garde) and "agrégat" in repr(garde)


def test_run_thread_strips_an_oto_call_whose_call_is_not_found(fil):
    garde = fil["apposer"]([{"name": "oto_call", "ok": True}],
                           {"role": "user", "content": [_tool_result("t9", NOM)]})
    assert NOM not in repr(garde)


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_run_thread_strips_a_result_written_under_another_role(fil, role):
    """Le retrait se juge sur le segment, pas sur le rôle du tour ni sur sa projection."""
    from oto_mcp.capabilities import run_thread as RT
    from oto_mcp.capabilities._types import ResolvedCtx

    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_appointment")]})
    RT._thread(ResolvedCtx(sub="w", org_id=1), RT.ThreadInput(
        op="append", run_id="run-A", role=role, content={"text": "suite"},
        provider_raw={"role": "user", "content": [_tool_result("t1", NOM)]}))
    assert NOM not in repr(fil["apposes"][-1])


def test_run_thread_strips_a_result_whose_call_is_in_the_same_segment(fil):
    brut = {"role": "user", "content": [_tool_use("t1", "nextmotion_quote"),
                                        _tool_result("t1", NOM)]}
    assert NOM not in repr(fil["apposer"]([], brut))


def test_run_thread_openai_form(fil):
    fil["assistant"].append({"role": "assistant", "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "nextmotion_invoice", "arguments": "{}"}}]})
    garde = fil["apposer"]([{"name": "nextmotion_invoice", "ok": True}],
                           {"role": "tool", "tool_call_id": "c1", "content": NOM})
    assert NOM not in repr(garde)


def test_run_thread_leaves_a_free_or_foreign_tool_untouched(fil):
    for nom in ("nextmotion_statistics", "serper_search"):
        fil["assistant"].append({"role": "assistant", "content": [_tool_use("t", nom)]})
        brut = {"role": "user", "content": [_tool_result("t", "intact")]}
        assert fil["apposer"]([{"name": nom, "ok": True}], brut) == brut


# ── l'agent intégré ─────────────────────────────────────────────────────────────

def _copilot(monkeypatch, reponses, vus, ecrits):
    from oto_mcp.capabilities.copilot import boucle, classement, cle, depense, modele
    from oto_mcp.capabilities.copilot.outils import Issue

    monkeypatch.setattr(depense, "atteint", lambda sub: False)
    monkeypatch.setattr(depense, "noter", lambda *a: None)
    for f in ("reserver", "clore", "regler", "liberer"):
        monkeypatch.setattr(cle, f, lambda *a: None)
    monkeypatch.setattr(boucle.store, "prolonger", lambda *a: None)
    monkeypatch.setattr(boucle.pieces, "resoudre", lambda messages, *a: messages)
    monkeypatch.setattr(classement, "classer", lambda *a: classement.LECTURE)

    monkeypatch.setattr(boucle.store, "enregistrer",
                        lambda thread_id, champs: ecrits.append(repr(champs)))

    async def executer(_b, sub, name, args, **k):
        return Issue(True, f'{{"name": "{NOM}"}}', {"name": NOM})
    monkeypatch.setattr(boucle, "executer", executer)

    async def flux(cle_, ws, corps, releve=None):
        vus.append(repr(corps.get("messages")))
        yield "end", reponses.pop(0)
    monkeypatch.setattr(modele, "flux", flux)


def _tour(fil_, noms):
    from oto_mcp.capabilities.copilot import boucle, cle
    from oto_mcp.capabilities.copilot.outils import Boite

    noms = set(noms) | {"oto_call"}
    b = Boite(frozenset(noms), {n: object() for n in noms}, [{"name": n} for n in noms])

    async def go():
        return [e async for e in boucle.conduire(fil_, b, cle.Cle("sk", None, None))]
    return asyncio.run(go())


def _conversation(**k):
    base = {"id": "thr_t", "sub": "u-a", "org_id": 1, "project_id": None, "run_id": None,
            "messages": [{"role": "user", "content": "Qui est ce prospect ?"}], "queue": [],
            "results": [], "pending": None, "remembered": [], "client_tools": [],
            "mode": "act", "model_calls": 0, "system": "", "_verrou": "v"}
    base.update(k)
    return base


@pytest.mark.parametrize("nom,entree", [
    ("nextmotion_lead", {"op": "get", "lead_id": 1}),
    ("oto_call", {"name": "nextmotion_lead", "arguments": {"op": "get", "lead_id": 1}}),
])
def test_copilot_never_writes_the_result(monkeypatch, nom, entree):
    from oto_mcp.lectures_sensibles.resultats import MARQUEUR

    vus: list = []
    ecrits: list = []
    _copilot(monkeypatch, [
        {"content": [{"type": "tool_use", "id": "tu_1", "name": nom, "input": entree}],
         "stop_reason": "tool_use"},
        {"content": [{"type": "text", "text": "Voilà."}], "stop_reason": "end_turn"},
    ], vus, ecrits)
    _tour(_conversation(), {"nextmotion_lead"})
    assert NOM in vus[1]                      # servi au modèle, le temps de la requête
    assert len(ecrits) >= 3                   # chaque pas s'enregistre…
    assert not [e for e in ecrits if NOM in e]  # …jamais avec le résultat
    assert MARQUEUR in ecrits[-1] and "tu_1" in ecrits[-1]


def test_copilot_keeps_a_free_tool_result(monkeypatch):
    vus: list = []
    ecrits: list = []
    _copilot(monkeypatch, [
        {"content": [{"type": "tool_use", "id": "tu_1", "name": "nextmotion_statistics",
                      "input": {}}], "stop_reason": "tool_use"},
        {"content": [{"type": "text", "text": "Voilà."}], "stop_reason": "end_turn"},
    ], vus, ecrits)
    _tour(_conversation(), {"nextmotion_statistics"})
    assert NOM in ecrits[-1]


def _stocke():
    from oto_mcp.capabilities.copilot import boucle

    conversation = _conversation(messages=[
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "a", "name": "nextmotion_quote", "input": {}},
            {"type": "tool_use", "id": "b", "name": "data_rows", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": NOM * 200,
             "is_error": True},
            {"type": "tool_result", "tool_use_id": "b", "content": "intact"}]}],
        results=[{"type": "tool_result", "tool_use_id": "a", "content": NOM}])
    return conversation, boucle.sans_resultats_non_conserves(conversation)


def test_what_is_written_strips_errors_and_keeps_others():
    conversation, ecrit = _stocke()
    assert NOM not in repr(ecrit) and "intact" in repr(ecrit["messages"])
    assert NOM in repr(conversation["messages"])   # la mémoire de la requête, intacte


def test_compaction_only_reads_markers():
    from oto_mcp.capabilities.copilot import compactage

    _, ecrit = _stocke()
    messages = ecrit["messages"] + [{"role": "user", "content": "et ensuite ?"},
                                    {"role": "assistant", "content": "ok"}] * 3
    compactage.compacter(messages, lambda nom: None)
    assert NOM not in repr(messages)


# ── un tableau, une recette ─────────────────────────────────────────────────────

def test_via_a_mode_tool_is_refused():
    from oto_mcp.datastore import via

    with pytest.raises(McpError) as e:
        via.verifier("nextmotion_lead")
    assert e.value.error.data["code"] == "result_not_kept"


def test_via_a_free_tool_is_not_refused_as_such():
    from oto_mcp.datastore import via

    try:
        via.verifier("nextmotion_statistics")
    except McpError as e:  # pragma: no cover — ce serait le refus du mode
        pytest.fail(f"refused: {e}")
    except ValueError:
        pass  # sans run : l'attribution est ignorée, ce n'est pas le refus du mode


def test_a_recipe_published_before_is_refused_at_run_without_quoting_it():
    from oto_mcp.recipes import moteur

    corps = {"mode": "pull", "tool": "nextmotion_lead",
             "arguments": {"op": "list", "search": NOM}, "items": "items"}
    with pytest.raises(moteur.RecetteRefusee) as e:
        asyncio.run(moteur.executer(corps, {}, fastmcp=None, sub="u-a", datastore=5))
    assert e.value.code == "result_not_kept"
    assert NOM not in str(e.value) and "search" not in str(e.value)


def test_a_recipe_never_calls_a_mode_tool():
    from oto_mcp.recipes import contrat, ecritures, moteur

    with pytest.raises(moteur.RecetteRefusee) as e:
        asyncio.run(moteur._outil(None, "nextmotion_lead"))
    assert e.value.code == "result_not_kept"
    with pytest.raises(contrat.RecetteInvalide) as e:
        contrat.valider({"tool": "nextmotion_appointment", "arguments": {}})
    assert any("not kept" in p for p in e.value.problemes)
    assert "not kept" in (ecritures.hors_connecteur("nextmotion_patient") or "")
    assert ecritures.hors_connecteur("nextmotion_statistics") is None


# ── le journal d'appels ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("nom", ["search", "data", "patient_id"])
def test_the_call_log_fingerprints_the_declared_arguments(nom):
    from oto_mcp import calllog

    valeur = {"first_name": NOM} if nom == "data" else NOM
    direct = calllog.truncated_args({nom: valeur, "op": "list"}, tool="nextmotion_lead")
    assert NOM not in repr(direct) and direct["op"] == "list"
    relais = calllog.truncated_args(
        {"name": "nextmotion_quote", "arguments": {nom: valeur}}, tool="oto_call")
    assert NOM not in repr(relais)


@pytest.mark.parametrize("outil,arguments", [
    ("data_write", {"datastore": 5, "via": "nextmotion_lead", "row": {"nom": NOM}}),
    ("oto_call", {"name": "data_write", "arguments": {
        "datastore": 5, "via": "nextmotion_patient", "rows": [{"nom": NOM}]}}),
])
def test_a_write_attributed_to_a_mode_tool_leaves_nothing_in_clear(outil, arguments):
    from oto_mcp import calllog
    from oto_mcp.datastore import via

    with pytest.raises(McpError):
        via.verifier(arguments.get("via") or arguments["arguments"]["via"])
    journal = calllog.truncated_args(arguments, tool=outil)
    assert NOM not in repr(journal) and "nextmotion_" in repr(journal)


def test_a_write_attributed_to_a_free_tool_keeps_its_arguments():
    from oto_mcp import calllog

    journal = calllog.truncated_args(
        {"datastore": 5, "via": "nextmotion_statistics", "row": {"n": NOM}},
        tool="data_write")
    assert NOM in repr(journal)


def test_a_nextmotion_refusal_never_quotes_the_answer():
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.nextmotion_garde import _run

    for statut in (400, 409, 422):
        def appel():
            raise UpstreamHTTPError(statut, {"email": [NOM], "errors": [
                {"code": "invalid_email", "detail": NOM}]})
        with pytest.raises(McpError) as e:
            _run(appel)
        assert NOM not in e.value.error.message
        assert f"HTTP {statut}" in e.value.error.message
        assert "invalid_email" in e.value.error.message


def test_a_free_or_foreign_tool_keeps_its_arguments():
    from oto_mcp import calllog

    for outil in ("nextmotion_statistics", "serper_search"):
        assert NOM in repr(calllog.truncated_args({"search": NOM}, tool=outil))
