"""Anthropic model calls on a SHARED key, counted IN TOKENS in the common call journal.

A model call of the hosted agents' runner (`capabilities/runner_jobs._regler_un_tour`)
or of the in-app agent (`capabilities/copilot/boucle._un_appel`), paid by a re-billed
key (the platform's, or the primary tenant's — `access/credits.rang_refacture`), is
written down as ONE journal line per turn, whatever the units budget does with it
(`access/credits_tours`, in `enforce`, `report` or `off`): the journal is where model
calls are counted, the budget only charges them. `oto_admin_model_spend` reads them
here (`jetons_du_jour`), and the usage lens serves its model and tokens as fields
(`org.usage.calls`, `usage.BILLABLE_TOUR_ARGS`).

The line (`tool_calls`, `kind='settlement'`, `journal_jour.KIND_RELEVE`, like the
OpenRouter turns of `tours_au_cout`): tool = `anthropic`, `key_mode` = the rung of the
key that paid, `sub` = the account the call ran for, `org_id`, `run_id` when the call
belongs to a run, `call_uid` = the turn's key (`credits_tours.cle_du_tour`,
`copilot/cle.uid_du_tour`), `quantity` NULL (one turn), and in `args` the four token
counts under the provider's own names (`credits_tours.UNITES_DU_MODELE`), the model
(without its snapshot date, `credits_tours.cle_du_modele`) and what identifies the turn
(job, attempt and turn; or the in-app conversation). No price, no money: what a token
costs is the commerce's.

**The key of a turn is deterministic** (`call_uid`): `runner:<job>:<attempt>:<turn>`
(`credits_tours.cle_du_tour`) or `copilot:<conversation>:<rank>` (`copilot/cle.uid_du_tour`),
built from what identifies ONE paid call, never from the clock or a random draw. A report
the runner's worker replays (it got no answer) is the same call of the same attempt: same
key, written once (`usage.inserer_tour_en_jetons`). A new attempt runs the agent again
and pays new calls: they are new turns, under new keys. A reader that sees the same key
twice — a page read twice, a line written twice more than a day apart — is looking at
ONE turn.

**A line that cannot be written never cuts the turn** (`compter_tour`): the call has
happened and been paid. Since this line is the trace of a paid turn, its loss is never
silent, whatever the units budget's mode: an error event to the error tracker, with the
turn (its key, org, job or conversation, model, token counts — never any content), and
a count in the units budget's signals (`limite_refus_top.noter_credits`,
`unjournaled:anthropic`, read by `oto_admin_monitoring op=transport`).

What this does NOT count: a turn on the org's OWN key (the org pays its provider, and
the runner's worker does not report it), nor a turn the worker never reported (it died
between the call and the report).
"""
from __future__ import annotations

import logging
import time
from datetime import date
from typing import Optional

from . import limite_refus_top
from .access import credits_tours as tours
from .calllog import truncated_args
from .db import usage
from .db.journal_jour import KIND_RELEVE

logger = logging.getLogger(__name__)

#: The tool of a model turn's journal line: the provider (`credits_tours.MODELE_CONNECTOR`),
#: declared where the usage lens reads it (`usage.OUTILS_DES_TOURS`).
OUTIL = usage.OUTIL_TOURS_EN_JETONS
#: The signal counted when a turn's line could not be written.
SIGNAL_PERTE = f"unjournaled:{OUTIL}"


def journaliser_tour(uid: str, *, model: Optional[str], sub: str, org: int,
                     run_id: Optional[str], tokens: dict, key_mode: str,
                     meta: dict) -> bool:
    """Writes the journal line of one Anthropic call. `tokens` maps the four units to
    their counts (a missing one reads 0). Returns False when that turn is already
    written. Raises when the journal cannot be written."""
    jetons = {u: int(tokens.get(u) or 0) for u in tours.UNITES_DU_MODELE}
    ligne = {
        "kind": KIND_RELEVE, "tool": OUTIL, "sub": sub, "org_id": int(org),
        "run_id": run_id, "ok": True, "duration_ms": 0, "call_uid": uid,
        "key_mode": key_mode,
        # À plat : `truncated_args` rend un objet imbriqué en texte.
        "args": truncated_args({**meta, **jetons,
                                "model": tours.cle_du_modele(model) if model else None}),
    }
    return usage.inserer_tour_en_jetons(ligne)


def jetons_du_jour(key_mode: str, jour: date) -> dict[Optional[str], dict[str, int]]:
    """Per model, the tokens the journal counted for one UTC day under a key rung."""
    return usage.jetons_des_tours_du_jour(OUTIL, key_mode, jour, tours.UNITES_DU_MODELE)


def compter_tour(uid: str, *, model: Optional[str], sub: str, org: int,
                 run_id: Optional[str], tokens: dict, key_mode: str,
                 meta: dict) -> Optional[bool]:
    """`journaliser_tour`, for a call that HAS happened: never raises. Returns what it
    returns, or None when the line could not be written — then the loss is reported
    (`signaler_perte`) and the turn goes on."""
    try:
        return journaliser_tour(uid, model=model, sub=sub, org=org, run_id=run_id,
                                tokens=tokens, key_mode=key_mode, meta=meta)
    except Exception:  # noqa: SILENT — signaler_perte journalise, signale et compte la perte
        signaler_perte(uid, model=model, org=org, tokens=tokens, key_mode=key_mode,
                       meta=meta)
        return None


def signaler_perte(uid: str, *, model: Optional[str], org: int, tokens: dict,
                   key_mode: str, meta: dict) -> None:
    """A paid turn whose line is lost: logged, sent to the error tracker with the turn,
    and counted as a signal. Only identifiers and counts — `meta` carries the job,
    attempt and turn or the conversation, never any content. Never raises."""
    jetons = {u: tokens.get(u) for u in tours.UNITES_DU_MODELE}
    tour = {"call_uid": uid, "org_id": org, "model": model, "key_mode": key_mode,
            **{k: v for k, v in meta.items() if isinstance(v, (int, str, bool))},
            **jetons}
    logger.warning("tour de modèle %s NON journalisé — %s", uid, tour, exc_info=True)
    try:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("oto.journal", "tour_non_journalise")
            scope.set_context("tour", tour)
            sentry_sdk.capture_message(f"model turn not journaled: {uid}", level="error")
    # noqa: SILENT — le suivi d'erreurs indisponible ne coupe pas le tour
    except Exception:
        pass
    try:
        mode = tours.mode_du_modele(model, tours.surface_du_tour(uid))
        limite_refus_top.noter_credits(SIGNAL_PERTE, f"org:{int(org)}", mode, time.time())
    # noqa: SILENT — le compteur indisponible ne coupe pas le tour (le journal l'a dit)
    except Exception:
        logger.warning("tour %s : signal de perte non compté", uid, exc_info=True)
