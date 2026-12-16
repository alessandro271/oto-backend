"""Les textes servis qui montrent un appel `oto_call(…)` citent ses VRAIS paramètres.

Constaté en relisant les refus de la face MCP : l'indication du refus `tool_not_mounted`
disait `oto_call(name='…', args={…})`, alors que le paramètre s'appelle `arguments`. Un
agent qui suivait l'indication au mot près était refusé — sur le chemin même qu'on lui
prescrivait pour s'en sortir.

Le nom des paramètres est lu sur l'outil enregistré (`meta.register`), jamais recopié :
un renommage d'`oto_call` fait rougir chaque texte qui le cite encore à l'ancienne.

Logique pure : aucun accès DB (convention `CLAUDE.md` §Tests).
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from oto_mcp.tools import meta

RACINE = Path(__file__).resolve().parents[1] / "oto_mcp"

#: Un appel `oto_call(…)` écrit dans un texte (sans parenthèse imbriquée) — pas sa
#: définition (`def oto_call(`).
_APPEL = re.compile(r"(?<!def )\boto_call\(([^()]*)\)")
#: Un mot-clé `nom=` dans cet appel (pas `==`).
_MOT_CLE = re.compile(r"(?:^|[,(\s])(\w+)\s*=(?!=)")
#: Un paramètre cité par sa seule place : `oto_call(name, arguments)`.
_POSITIONNEL = re.compile(r"^\s*\w+\s*(?:,\s*\w+\s*)*$")


def _parametres_d_oto_call() -> set[str]:
    from fastmcp import FastMCP

    m = FastMCP("t")
    meta.register(m)
    outil = asyncio.run(m.get_tool("oto_call"))
    return set((outil.parameters or {}).get("properties") or {})


def _parametres_cites(texte: str) -> list[tuple[str, str]]:
    """`(appel, paramètre)` pour chaque paramètre que cite un appel `oto_call(…)`."""
    cites = []
    for m in _APPEL.finditer(texte):
        corps = m.group(1)
        noms = _MOT_CLE.findall(corps)
        if not noms and _POSITIONNEL.match(corps):
            noms = [n.strip() for n in corps.split(",")]
        cites.extend((m.group(0), n) for n in noms)
    return cites


def test_le_banc_lit_les_parametres_reels():
    params = _parametres_d_oto_call()
    assert {"name", "arguments"} <= params and "args" not in params
    assert _parametres_cites("oto_call(name='x', args={{…}})") == [
        ("oto_call(name='x', args={{…}})", "name"),
        ("oto_call(name='x', args={{…}})", "args")]
    assert [n for _, n in _parametres_cites("via `oto_call(name, arguments)`")] == [
        "name", "arguments"]


def test_l_indication_de_l_outil_non_monte_cite_arguments():
    from fastmcp.exceptions import NotFoundError
    from oto_mcp.error_taxonomy import classify

    info = classify(NotFoundError("Unknown tool: 'zoho_record'"))
    assert info.code == "tool_not_mounted"
    cites = _parametres_cites(info.hint)
    assert cites, "l'indication montre l'appel à faire"
    assert {n for _, n in cites} <= _parametres_d_oto_call(), cites
    assert "arguments" in {n for _, n in cites}


def _textes_servis():
    for chemin in sorted(RACINE.rglob("*")):
        if chemin.suffix in {".py", ".md", ".yaml", ".yml", ".txt", ".json"}:
            yield chemin


@pytest.mark.parametrize("chemin", [
    pytest.param(c, id=str(c.relative_to(RACINE))) for c in _textes_servis()
    if "oto_call(" in c.read_text(encoding="utf-8", errors="ignore")])
def test_tout_appel_d_oto_call_ecrit_cite_ses_vrais_parametres(chemin):
    """Descriptions, guides, indications : tout texte du serveur qui montre un appel
    `oto_call(…)` n'y cite que des paramètres qui existent."""
    reels = _parametres_d_oto_call()
    faux = [(appel, n) for appel, n in
            _parametres_cites(chemin.read_text(encoding="utf-8", errors="ignore"))
            if n not in reels]
    assert not faux, f"paramètres d'oto_call inexistants : {faux}"
