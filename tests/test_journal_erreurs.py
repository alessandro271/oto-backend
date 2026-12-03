"""Journaux applicatifs : la trace d'une erreur levée pendant un appel garde le TYPE et la
pile, jamais le message (#2067, `oto_mcp/journal_erreurs.py`).

Ce que ce fichier verrouille :
- `trace_sans_message` : la pile et l'enchaînement restent, aucun message ;
- chaque logger de `JOURNAUX_D_APPEL` écrit sans message une erreur amont, SQL ou
  quelconque, une fois `installer()` passé ;
- de bout en bout, un outil en échec servi par fastmcp ne laisse pas son message ;
- la dictée ne journalise pas le message d'une transcription en échec ;
- la production refuse de démarrer au niveau DEBUG.

Toutes les valeurs sont factices.
"""
from __future__ import annotations

import asyncio
import io
import logging

import pytest

from oto_mcp import journal_erreurs

SENTINELLE = "SENTINELLE-2067"


def _capture(nom: str):
    """Un handler au format ordinaire, posé sur le logger `nom` lui-même."""
    flux = io.StringIO()
    handler = logging.StreamHandler(flux)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    journal = logging.getLogger(nom)
    journal.addHandler(handler)
    return flux, lambda: journal.removeHandler(handler)


def _amont():
    from oto.tools.common.errors import UpstreamHTTPError
    return UpstreamHTTPError(400, {"detail": SENTINELLE})


def _sql():
    import psycopg
    return psycopg.errors.NotNullViolation(f"null value in column, row ({SENTINELLE})")


def _quelconque():
    return RuntimeError(SENTINELLE)


@pytest.fixture(autouse=True)
def _filtres():
    journal_erreurs.installer()


def test_the_trace_keeps_the_stack_and_the_chain_never_the_message():
    def profond():
        raise ValueError(SENTINELLE)

    try:
        try:
            profond()
        except ValueError as e:
            raise KeyError(SENTINELLE) from e
    except KeyError as e:
        trace = journal_erreurs.trace_sans_message(e)
    assert SENTINELLE not in trace
    assert "profond" in trace and "ValueError (message withheld)" in trace
    assert "KeyError (message withheld)" in trace and "direct cause" in trace


@pytest.mark.parametrize("nom", journal_erreurs.JOURNAUX_D_APPEL)
@pytest.mark.parametrize("erreur", [_amont, _sql, _quelconque])
def test_every_call_logger_writes_the_type_never_the_message(nom, erreur):
    flux, retirer = _capture(nom)
    try:
        try:
            raise erreur()
        except Exception:
            logging.getLogger(nom).exception("en échec")
    finally:
        retirer()
    texte = flux.getvalue()
    assert "en échec" in texte and "(message withheld)" in texte
    assert SENTINELLE not in texte


def test_installing_twice_adds_one_filter():
    journal_erreurs.installer()
    for nom in journal_erreurs.JOURNAUX_D_APPEL:
        filtres = [f for f in logging.getLogger(nom).filters
                   if isinstance(f, journal_erreurs.TypeSeulement)]
        assert len(filtres) == 1


def test_a_failing_tool_served_by_fastmcp_leaves_no_message():
    from fastmcp import Client, FastMCP

    m = FastMCP("t")

    @m.tool()
    def en_echec() -> dict:
        raise _amont()

    async def appel():
        async with Client(m) as c:
            return await c.call_tool("en_echec", {}, raise_on_error=False)

    flux, retirer = _capture("fastmcp.server.server")
    try:
        asyncio.run(appel())
    finally:
        retirer()
    texte = flux.getvalue()
    assert "Error calling tool" in texte and "UpstreamHTTPError (message withheld)" in texte
    assert SENTINELLE not in texte


def test_a_failed_transcription_is_not_logged_with_its_message(monkeypatch, caplog):
    from types import SimpleNamespace

    from oto_mcp.capabilities.copilot import dictee

    async def outil():
        return object()

    async def executer(*a, **k):
        return SimpleNamespace(ok=False, donnees={"error": f"cannot transcribe {SENTINELLE}"},
                               texte="")

    monkeypatch.setattr(dictee, "_outil", outil)
    monkeypatch.setattr(dictee, "_deposer", lambda sub, data, mime: {"ref": "r"})
    monkeypatch.setattr(dictee, "_supprimer", lambda sub, source: None)
    monkeypatch.setattr(dictee, "executer", executer)
    with caplog.at_level(logging.WARNING, logger=dictee.logger.name):
        out = asyncio.run(dictee.transcrire("sub-1", 7, b"x", "audio/webm", 1.0, None))
    assert out["ok"] is False and SENTINELLE in out["message"]   # rendu à la personne
    assert "non transcrite" in caplog.text and SENTINELLE not in caplog.text


@pytest.mark.parametrize("env,niveau,refuse", [
    ("prod", "DEBUG", True), ("prod", "debug", True), ("prod", "INFO", False),
    ("prod", None, False), ("preprod", "DEBUG", False), (None, "DEBUG", False),
])
def test_production_refuses_to_start_at_debug(monkeypatch, env, niveau, refuse):
    for nom, valeur in (("OTO_ENV", env), ("LOG_LEVEL", niveau)):
        if valeur is None:
            monkeypatch.delenv(nom, raising=False)
        else:
            monkeypatch.setenv(nom, valeur)
    if refuse:
        with pytest.raises(journal_erreurs.NiveauInterdit):
            journal_erreurs.verifier_niveau()
    else:
        journal_erreurs.verifier_niveau()
