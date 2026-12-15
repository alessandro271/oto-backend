"""La configuration NON SECRÈTE de la porte d'un webhook, jugée à la POSE.

`runner.trigger.hook_auth` (`PUT /api/me/runner/triggers/{id}/hook-auth`) pose le mode
d'un agent et, depuis le 15/12/2026, ce qui le DÉCRIT sans être un secret
(`runner_triggers.hook_auth_config`) :

- `params` — les paramètres de signature d'un agent `hmac` (`signature_hmac.
  depuis_dict`), ou l'en-tête d'un agent `static_header` (`{"header": "X-Api-Key"}`) ;
- `setup_until` — la fin de la fenêtre d'INSTALLATION : tant que le secret de la source
  n'est pas collé, l'adresse privée de l'agent répond 200 à l'essai d'une source, sans
  rien enfiler (`runner_hook._ping_d_installation`).

Ce module ne touche pas la base : il valide ce que la pose demande et rend la
configuration à écrire. La capacité écrit.
"""
from __future__ import annotations

import datetime
from typing import Any, Optional

from .. import runner_hook, signature_hmac
from ._types import AuthzDenied

#: La fenêtre d'installation la plus longue : le temps de créer le webhook chez la
#: source et d'en recopier le secret. Au-delà, c'est une porte qui répond à tout.
FENETRE_MAX_MIN = 60


def params_a_poser(nom: str, demandes: Optional[dict], actuel: dict) -> Optional[dict]:
    """Les `params` à stocker pour le préréglage `nom`, validés — ou un refus nommé.

    `hmac` : exigés (ceux de la demande, sinon ceux déjà posés pour `hmac`).
    `static_header` : facultatifs (`{"header": …}`, défaut `x-webhook-token`).
    Tout autre préréglage : refusés — un fournisseur connu porte déjà les siens."""
    p = runner_hook.prereglage(nom)
    avant = (runner_hook.config_du_hook(actuel).get("params")
             if actuel.get("hook_auth") == nom else None)
    if p.nom == runner_hook.HMAC:
        brut = demandes if demandes is not None else avant
        if brut is None:
            raise AuthzDenied(
                400, "missing_hook_auth_params",
                "`hmac` needs `hook_auth_params`: at least `header`, the header that "
                "carries the signature. For a known sender, pick its preset instead "
                f"({', '.join(signature_hmac.PRESETS)}).")
        try:
            return signature_hmac.depuis_dict(brut).en_dict()
        except signature_hmac.ParametresInvalides as e:
            raise AuthzDenied(400, "invalid_hook_auth_params", str(e)) from e
    if p.schema == runner_hook.STATIC_HEADER:
        brut = demandes if demandes is not None else avant
        if brut is None:
            return None
        if not isinstance(brut, dict) or set(brut) - {"header"}:
            raise AuthzDenied(400, "invalid_hook_auth_params",
                              "`static_header` takes only `{\"header\": \"<name>\"}`.")
        try:
            entete = signature_hmac.nom_d_entete(brut.get("header"), "header")
        except signature_hmac.ParametresInvalides as e:
            raise AuthzDenied(400, "invalid_hook_auth_params", str(e)) from e
        if entete == "authorization":
            raise AuthzDenied(400, "invalid_hook_auth_params",
                              "`Authorization` is the `bearer` mode: pick `bearer`.")
        return {"header": entete}
    if demandes is not None:
        raise AuthzDenied(
            400, "hook_auth_params_not_accepted",
            f"`{nom}` takes no `hook_auth_params`: only `hmac` (signature parameters) "
            "and `static_header` (the header name) do.")
    return None


def juger_la_fenetre(nom: str, minutes: Optional[int], secret: Optional[str]) -> None:
    """La fenêtre d'installation n'a de sens que sur un préréglage dont le secret
    vient de la SOURCE, et seulement tant qu'il n'est pas collé."""
    if minutes is None:
        return
    if not runner_hook.prereglage(nom).secret_de_la_source:
        raise AuthzDenied(
            400, "setup_window_not_applicable",
            f"`{nom}` does not wait for a secret made by the sender: no setup window. "
            "It applies to `standard_webhooks`, `hmac` and its presets, and `minari`.")
    if secret:
        raise AuthzDenied(
            400, "setup_window_with_secret",
            "a setup window only opens while NO signing secret is set: the secret given "
            "here would close it at once. Send one or the other.")


def config(nom: str, params: Optional[dict], minutes: Optional[int],
           secret_colle: bool, actuel: dict,
           maintenant: Optional[datetime.datetime] = None) -> dict:
    """La configuration à écrire. Une fenêtre demandée court `minutes` à partir de
    maintenant ; un secret collé la FERME ; sinon une fenêtre en cours sur le même
    préréglage continue (retoucher les paramètres ne la prolonge ni ne la coupe)."""
    out: dict[str, Any] = {}
    if params:
        out["params"] = params
    if minutes and not secret_colle:
        maintenant = maintenant or datetime.datetime.now(datetime.timezone.utc)
        out["setup_until"] = (maintenant + datetime.timedelta(minutes=minutes)).isoformat()
    elif not secret_colle and actuel.get("hook_auth") == nom:
        fin = runner_hook.config_du_hook(actuel).get("setup_until")
        if fin:
            out["setup_until"] = fin
    return out
