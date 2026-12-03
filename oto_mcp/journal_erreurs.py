"""Les traces d'erreur des journaux applicatifs : le TYPE et la pile, jamais le message.

Le message d'une exception peut recopier une donnée d'appel : le corps d'une réponse
amont, la ligne qu'une insertion SQL refuse, le texte d'une transcription. Les journaux
applicatifs, eux, quittent la machine. Ce module pose donc, sur chaque logger qui écrit la
trace d'une erreur levée PENDANT un appel (`JOURNAUX_D_APPEL`), un filtre qui écrit la
trace sans son message : le type qualifié, la pile, les exceptions enchaînées, rien
d'autre.

Un filtre ne vaut que pour le logger NOMMÉ (pas ses enfants) : chaque logger est donc
nommé. Il est posé par `server.main` AVANT `uvicorn.run`, dont la configuration de
journal remplace les handlers des loggers et garde leurs filtres (même mécanique que
`journal_secrets.installer_masques_du_journal`).

Le filtre remplit `record.exc_text`, que tout `logging.Formatter` reprend tel quel au
lieu de formater l'exception : `record.exc_info` reste en place pour qui le lit à part.

`verifier_niveau` refuse aussi de démarrer la production au niveau DEBUG : à ce niveau,
des bibliothèques tierces journalisent le détail des requêtes sortantes.
"""
from __future__ import annotations

import logging
import os
import traceback
from typing import Optional

#: Ce qui remplace le message d'une exception dans une trace.
RETENU = "(message withheld)"

#: Les loggers qui écrivent la trace d'une erreur levée pendant un appel : fastmcp
#: (« Error calling tool »), uvicorn (« Exception in ASGI application »), et ceux de ce
#: dépôt sur le chemin d'un appel (agent intégré, journal d'appels, `oto_call`).
JOURNAUX_D_APPEL = (
    "fastmcp.server.server",
    "uvicorn.error",
    "oto_mcp.calllog",
    "oto_mcp.tools.meta",
    "oto_mcp.capabilities.copilot.boucle",
    "oto_mcp.capabilities.copilot.routes",
    "oto_mcp.capabilities.copilot.annulation",
    "oto_mcp.capabilities.copilot.dictee",
)

_CAUSE = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXTE = "\nDuring handling of the above exception, another exception occurred:\n\n"


def type_de(e: BaseException) -> str:
    """Le nom qualifié du type de `e` (`module.Classe`, sans le module des natifs)."""
    t = type(e)
    module = getattr(t, "__module__", "") or ""
    return t.__qualname__ if module in ("builtins", "") else f"{module}.{t.__qualname__}"


def trace_sans_message(e: BaseException) -> str:
    """La trace de `e` comme `traceback.format_exception`, chaque exception de la chaîne
    réduite à son type : la pile et l'enchaînement restent, aucun message."""
    morceaux: list[str] = []
    vus: set[int] = set()

    def ecrire(x: Optional[BaseException]) -> None:
        if x is None or id(x) in vus:
            return
        vus.add(id(x))
        if x.__cause__ is not None:
            ecrire(x.__cause__)
            morceaux.append(_CAUSE)
        elif x.__context__ is not None and not x.__suppress_context__:
            ecrire(x.__context__)
            morceaux.append(_CONTEXTE)
        if x.__traceback__ is not None:
            morceaux.append("Traceback (most recent call last):\n")
            morceaux.extend(traceback.format_tb(x.__traceback__))
        morceaux.append(f"{type_de(x)} {RETENU}\n")

    ecrire(e)
    return "".join(morceaux).rstrip("\n")


class TypeSeulement(logging.Filter):
    """Écrit la trace d'une erreur sans son message (`trace_sans_message`). Un filtre de
    journal ne lève jamais : une trace illisible se réduit au type."""

    def filter(self, record: logging.LogRecord) -> bool:
        info = record.exc_info
        if info and info[1] is not None:
            try:
                record.exc_text = trace_sans_message(info[1])
            # noqa: SILENT — un journal ne casse pas l'appel ; la trace se réduit au type
            except Exception:  # noqa: BLE001
                record.exc_text = f"{type_de(info[1])} {RETENU}"
        return True


def installer() -> None:
    """Pose `TypeSeulement` sur chaque logger de `JOURNAUX_D_APPEL` — une fois, même
    rappelé."""
    for nom in JOURNAUX_D_APPEL:
        journal = logging.getLogger(nom)
        if not any(isinstance(f, TypeSeulement) for f in journal.filters):
            journal.addFilter(TypeSeulement())


class NiveauInterdit(RuntimeError):
    """La production ne démarre pas au niveau DEBUG."""


def verifier_niveau() -> None:
    """Refuse de démarrer la production (`OTO_ENV=prod`) avec `LOG_LEVEL=DEBUG` : à ce
    niveau, des bibliothèques tierces journalisent le détail des requêtes sortantes. Le
    niveau DEBUG reste permis hors production (poste, tests)."""
    from . import config
    niveau = (os.environ.get("LOG_LEVEL") or "INFO").strip().upper()
    if niveau == "DEBUG" and config.origine_du_process() == config.PROD:
        raise NiveauInterdit(
            "LOG_LEVEL=DEBUG refusé en production (OTO_ENV=prod) : à ce niveau, le détail "
            "des requêtes sortantes part au journal. INFO ou au-dessus.")
