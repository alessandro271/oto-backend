"""Un refus nommé d'une capacité, sur la face MCP, garde son code et son statut (#2218).

L'adaptateur (`capabilities/_mcp_adapter.py`) levait `McpError(message=…)` et ne passait
`data={"code": …}` que pour un refus à `retry_after`. Le journal d'appels ne gardait donc
que le message, et `error_kind` lisait `invalid_input` pour tout refus — un 502
`sandbox_failed` ou un 504 `recipe_timeout` compris, « corrige ton appel » sur un appel
qui était juste.

Ces bancs vérifient les trois bouts : les données de l'erreur (code et statut, toujours),
le texte du journal (le code en tête), la catégorie (tirée du statut par la taxonomie).
Et que le message rendu à l'agent ne change pas.

Logique pure : sink stubbé, aucun accès DB (convention `CLAUDE.md` §Tests).
"""
import asyncio
import types

import pytest
from fastmcp.exceptions import ToolError
from mcp.types import INVALID_PARAMS
from pydantic import BaseModel

from oto_mcp import calllog, error_taxonomy
from oto_mcp.capabilities import _mcp_adapter
from oto_mcp.capabilities._types import AuthzDenied, Capability, ResolvedCtx
from oto_mcp.mcp_errors import McpError

#: (statut, code, message, error_kind attendu) — un refus d'entrée, un conflit, une
#: panne d'exécution (délai), une panne du bac à sable.
CAS = [
    (400, "invalid_params", "`params.limit` must be an integer.", "invalid_input"),
    (409, "not_published", "The recipe has no published version yet.", "invalid_input"),
    (504, "recipe_timeout", "The code recipe did not return its receipt within 75 s.",
     "upstream_timeout"),
    (502, "sandbox_failed", "The sandbox exited with status 1.", "upstream_5xx"),
]


class _In(BaseModel):
    op: str = "run"


def _refus_servi(monkeypatch, statut: int, code: str, message: str) -> McpError:
    """L'erreur que la face MCP lève pour `AuthzDenied(statut, code, message)`."""
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")

    def _handler(ctx, inp):
        raise AuthzDenied(statut, code, message)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.recette", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_recette"))
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    return e.value


@pytest.mark.parametrize("statut,code,message,_kind", CAS)
def test_tout_refus_porte_son_code_et_son_statut(monkeypatch, statut, code, message,
                                                 _kind):
    erreur = _refus_servi(monkeypatch, statut, code, message)
    assert erreur.error.data == {"code": code, "status": statut}
    # Inchangés : le code JSON-RPC et le message de la capacité.
    assert erreur.error.code == INVALID_PARAMS
    assert erreur.error.message == message


def test_un_refus_a_retry_after_garde_ses_secondes(monkeypatch):
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")

    def _handler(ctx, inp):
        raise AuthzDenied(429, "sandbox_busy", "All sandbox places are taken.",
                          retry_after=30)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.occupe", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_occupe"))
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    assert e.value.error.data == {"code": "sandbox_busy", "status": 429,
                                  "retry_after_seconds": 30}


@pytest.mark.parametrize("statut,code,message,kind", CAS)
def test_la_categorie_suit_le_statut_et_le_message_ne_change_pas(
        monkeypatch, statut, code, message, kind):
    """`error_kind` (journal, banc plus bas) et la catégorie de l'enveloppe (agent) :
    la même `classify`. Le message rendu reste celui de la capacité, mot pour mot."""
    erreur = _refus_servi(monkeypatch, statut, code, message)
    info = error_taxonomy.classify(erreur)
    assert info.code == kind
    assert info.message == message
    # FastMCP enveloppe l'erreur d'un outil dans un `ToolError` : même verdict.
    try:
        raise ToolError(f"Error calling tool 't_recette': {erreur}") from erreur
    except ToolError as enveloppe:
        assert error_taxonomy.classify(enveloppe).code == kind
        assert calllog.erreur_journalisable("t_recette", enveloppe).startswith(f"{code}: ")


def test_un_500_d_une_capacite_est_une_panne_interne(monkeypatch):
    """Un 500 posé par une capacité est notre propre défaut : `internal`, jamais un
    `upstream_5xx` qui inviterait à réessayer."""
    erreur = _refus_servi(monkeypatch, 500, "delete_failed", "The file could not be deleted.")
    info = error_taxonomy.classify(erreur)
    assert (info.code, info.retryable, info.message) == (
        "internal", False, "The file could not be deleted.")


def test_un_refus_sans_message_n_est_pas_double_dans_le_journal(monkeypatch):
    erreur = _refus_servi(monkeypatch, 404, "not_found", "")
    assert calllog.erreur_journalisable("t_recette", erreur) == "not_found"


# --- La ligne du journal, par le vrai middleware --------------------------------------

async def _drain():
    while calllog._PENDING:
        await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("statut,code,message,kind", CAS[:3])
async def test_la_ligne_du_journal_garde_le_code_et_la_categorie(
        monkeypatch, statut, code, message, kind):
    erreur = await asyncio.to_thread(_refus_servi, monkeypatch, statut, code, message)
    lignes: list = []

    async def sink(row):
        lignes.append(row)

    mw = calllog.ToolCallLogger(sink, server="oto", identity=lambda: {"sub": "u-1"})
    contexte = types.SimpleNamespace(
        message=types.SimpleNamespace(name="oto_recipe", arguments={"op": "run"}))

    async def call_next(_ctx):
        raise erreur

    with pytest.raises(McpError):
        await mw.on_call_tool(contexte, call_next)
    await _drain()

    (ligne,) = lignes
    assert ligne["ok"] is False
    assert ligne["error"] == f"{code}: {message}"
    assert ligne["error_kind"] == kind


# --- Un appel SENSIBLE ne garde qu'un code à nous, en forme de jeton ------------------
# Le journal d'un appel sensible tait le message et ne garde que la nature de l'erreur.
# Un `data.code` venu d'ailleurs (une erreur amont, du texte libre, un code trop long)
# ne doit pas y faire entrer ce que la rédaction devait taire.

SECRET = "Jeanne Martin, née le 02/03/1961"


def _sensible(monkeypatch):
    monkeypatch.setattr(calllog, "_cible_sensible", lambda tool, arguments=None: True)
    monkeypatch.setattr(calllog, "_nature_tue", lambda tool, arguments=None: "withheld")


def _amont(code) -> Exception:
    """Une erreur MCP qui n'est pas à nous (celle du SDK ou de FastMCP)."""
    from mcp.types import ErrorData
    from oto_mcp.mcp_errors import ErreurAmont, McpError
    if ErreurAmont is McpError:  # pragma: no cover — le SDK n'a pas de base distincte
        pytest.skip("pas de base d'erreur amont distincte dans ce SDK")
    try:
        return ErreurAmont(ErrorData(code=INVALID_PARAMS, message=SECRET,
                                     data={"code": code}))
    except TypeError:
        return ErreurAmont(INVALID_PARAMS, SECRET, {"code": code})


@pytest.mark.parametrize("code", [
    f"refused for {SECRET}",          # une phrase
    "a" * 65,                          # trop long
    "Jeanne_Martin",                   # majuscule : pas la forme d'un jeton
])
def test_un_code_qui_n_est_pas_un_jeton_ne_passe_pas(monkeypatch, code):
    _sensible(monkeypatch)
    from mcp.types import ErrorData
    erreur = McpError(ErrorData(code=INVALID_PARAMS, message=SECRET, data={"code": code}))
    texte = calllog.erreur_journalisable("t_sensible", erreur)
    assert texte == "withheld: McpError (message withheld)"
    assert "Jeanne" not in texte and "aaaa" not in texte


def test_le_code_d_une_erreur_amont_ne_passe_pas(monkeypatch):
    _sensible(monkeypatch)
    amont = _amont("patient_jeanne_martin")
    try:
        raise ToolError("Error calling tool 't_sensible'") from amont
    except ToolError as enveloppe:
        texte = calllog.erreur_journalisable("t_sensible", enveloppe)
    assert texte == "withheld: ToolError (message withheld)"
    assert "jeanne" not in texte.lower()


def test_le_code_d_un_refus_de_capacite_passe_meme_enveloppe(monkeypatch):
    erreur = _refus_servi(monkeypatch, 504, "recipe_timeout", SECRET)
    _sensible(monkeypatch)
    try:
        raise ToolError(f"Error calling tool 't_sensible': {erreur}") from erreur
    except ToolError as enveloppe:
        texte = calllog.erreur_journalisable("t_sensible", enveloppe)
    assert texte == "withheld: recipe_timeout (message withheld)"
