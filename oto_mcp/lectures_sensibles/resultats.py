"""Retirer d'un échange ENREGISTRÉ le résultat d'un outil servi sans conservation.

Deux formes d'échange sont enregistrées : le fil d'un run (le segment brut du fournisseur
de modèle, `run_messages.provider_raw`) et la conversation de l'agent intégré
(`copilot_threads`). Le résultat y est remplacé par `MARQUEUR` ; l'appel lui-même (nom,
succès) reste lisible. Ce module est PUR : il ne lit que ce qu'on lui passe, et dit d'un
outil s'il est servi sans conservation par la fonction qu'on lui donne.

Un outil est jugé sur son nom CANONIQUE (`nom_canonique`) : sans le préfixe d'un client
(`<serveur>__<outil>`) et, sous le préfixe d'outils d'un tenant, ramené au nom que le
serveur connaît (`acme_call` → `oto_call`, `tool_alias.canonical`).
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Optional

from ..tool_alias import canonical

#: Ce qui reste à la place d'un résultat retiré.
MARQUEUR = "[result not kept: this tool's results are not stored]"

_OTO_CALL = "oto_call"
#: Profondeur maximale d'un segment parcouru (un message, ses blocs, leur contenu). Au-delà,
#: le reste est jugé comme un résultat inconnu : retiré, jamais gardé sans avoir été vu.
_PROFONDEUR = 64


def nom_canonique(nom: Any, prefixe: str) -> str:
    """Le nom d'un outil tel que le serveur le connaît : sans aucun préfixe de client
    (`<x>__`), puis ramené au canonique sous le préfixe d'outils `prefixe` du tenant."""
    return canonical(str(nom or "").rsplit("__", 1)[-1], prefixe)


def _arguments(brut: Any) -> dict:
    if isinstance(brut, dict):
        return brut
    if isinstance(brut, str):
        try:
            v = json.loads(brut)
        except ValueError:  # des arguments illisibles ne nomment aucune cible
            return {}
        return v if isinstance(v, dict) else {}
    return {}


def _vise(nom: Any, args: Any, prefixe: str) -> str:
    nom = nom_canonique(nom, prefixe)
    return nom_canonique(_arguments(args).get("name"), prefixe) if nom == _OTO_CALL else nom


def appels(segment: Any, prefixe: str,
           profondeur: int = _PROFONDEUR) -> list[tuple[str, str]]:
    """Les appels d'outil d'un segment : `(id, outil visé)`, la cible d'un `oto_call`
    dépliée, les noms canoniques sous le préfixe d'outils `prefixe`. Trois formes : un
    bloc `tool_use` (`id`, `name`, `input`), un appel de fonction (`id`,
    `function: {name, arguments}`) et un item `function_call` (`call_id`, `name`,
    `arguments`)."""
    out: list[tuple[str, str]] = []
    if profondeur <= 0:
        return out
    if isinstance(segment, list):
        for v in segment:
            out.extend(appels(v, prefixe, profondeur - 1))
        return out
    if not isinstance(segment, dict):
        return out
    if segment.get("type") == "tool_use":
        out.append((str(segment.get("id") or ""),
                    _vise(segment.get("name"), segment.get("input"), prefixe)))
    elif segment.get("type") == "function_call":
        out.append((str(segment.get("call_id") or ""),
                    _vise(segment.get("name"), segment.get("arguments"), prefixe)))
    elif isinstance(segment.get("function"), dict):
        f = segment["function"]
        out.append((str(segment.get("id") or ""),
                    _vise(f.get("name"), f.get("arguments"), prefixe)))
    for k, v in segment.items():
        if k not in ("input", "function") and isinstance(v, (dict, list)):
            out.extend(appels(v, prefixe, profondeur - 1))
    return out


def marqueur(contenu: Any) -> str:
    """`MARQUEUR`, suivi de la taille du résultat servi (en caractères) : ce qui se
    garde d'un résultat retiré, c'est qu'il a existé et combien il pesait."""
    texte = contenu if isinstance(contenu, str) \
        else json.dumps(contenu, ensure_ascii=False, default=str)
    return f"{MARQUEUR} ({len(texte)} characters served)"


def _forme_resultat(segment: dict) -> Optional[tuple[str, Any, str]]:
    """`(clé du contenu, id de l'appel, nom de l'outil)` si `segment` est un résultat
    d'outil, sinon None. Formes : bloc `tool_result` (`tool_use_id` → `content`), message
    `role: tool` (`tool_call_id` → `content`), item `function_call_output` (`call_id` →
    `output`), et `functionResponse` (`name` → `response`, nommé sans id)."""
    if segment.get("type") == "tool_result":
        return "content", segment.get("tool_use_id"), ""
    if segment.get("role") == "tool" and "content" in segment:
        return "content", segment.get("tool_call_id"), ""
    if segment.get("type") == "function_call_output":
        return "output", segment.get("call_id"), ""
    return None


def a_des_resultats(segment: Any, profondeur: int = _PROFONDEUR) -> bool:
    """Le segment porte-t-il un résultat d'outil (`_forme_resultat`, ou une
    `functionResponse`), quel que soit le rôle sous lequel on l'écrit ? Un segment trop
    profond pour être vu en entier compte comme en portant un."""
    if profondeur <= 0:
        return True
    if isinstance(segment, list):
        return any(a_des_resultats(v, profondeur - 1) for v in segment)
    if not isinstance(segment, dict):
        return False
    if _forme_resultat(segment) or isinstance(segment.get("functionResponse"), dict):
        return True
    return any(a_des_resultats(v, profondeur - 1) for v in segment.values()
               if isinstance(v, (dict, list)))


def retirer(segment: Any, a_retirer: Callable[[Any], bool],
            profondeur: int = _PROFONDEUR, *,
            nom_a_retirer: Callable[[str], bool] = lambda _nom: True) -> Any:
    """Une copie de `segment` où le contenu de chaque résultat d'outil (`_forme_resultat`)
    dont l'identifiant satisfait `a_retirer` est le marqueur (`marqueur`). Une
    `functionResponse` se juge sur son nom tel qu'écrit (`nom_a_retirer`). Ce qui dépasse
    la profondeur parcourue est remplacé par le marqueur : on ne garde pas ce qu'on n'a
    pas vu."""
    if profondeur <= 0:
        return marqueur(segment) if isinstance(segment, (dict, list)) else segment
    if isinstance(segment, list):
        return [retirer(v, a_retirer, profondeur - 1, nom_a_retirer=nom_a_retirer)
                for v in segment]
    if not isinstance(segment, dict):
        return segment
    forme = _forme_resultat(segment)
    if forme:
        cle, ident, _ = forme
        return {**segment, cle: marqueur(segment.get(cle))} if a_retirer(ident) else segment
    reponse = segment.get("functionResponse")
    if isinstance(reponse, dict):
        if nom_a_retirer(str(reponse.get("name") or "")):
            return {**segment, "functionResponse": {
                **reponse, "response": marqueur(reponse.get("response"))}}
        return segment
    return {k: retirer(v, a_retirer, profondeur - 1, nom_a_retirer=nom_a_retirer)
            for k, v in segment.items()}


def retirer_de(segment: Any, appels_connus: Iterable[Any],
               sans_conservation: Callable[[str], bool], *, inconnus: bool,
               prefixe: str) -> Any:
    """`segment` sans les résultats des appels, lus dans `appels_connus`, dont l'outil visé
    est servi sans conservation. `inconnus` : retirer aussi le résultat d'un appel qu'on ne
    retrouve pas (on ne garde pas ce qu'on ne sait pas nommer). `prefixe` : le préfixe
    d'outils du tenant de l'échange (`garde.prefixe_d_outils`), sous lequel les noms se
    ramènent au canonique."""
    # Un même identifiant peut revenir d'un appel à l'autre (« 0 », « call_0 » selon le
    # fournisseur) : on garde TOUTES ses cibles, et une seule servie sans conservation
    # (ou innommée) suffit à retirer le résultat. Jamais l'inverse.
    vises: dict[str, list[str]] = {}
    for seg in appels_connus:
        for i, outil in appels(seg, prefixe):
            vises.setdefault(i, []).append(outil)

    def _a_retirer_nom(outil: str) -> bool:
        return not outil or sans_conservation(outil)

    def _reponse_a_retirer(nom: str) -> bool:
        # Une `functionResponse` ne porte que le nom de l'outil appelé : celui d'`oto_call`
        # ne dit pas sa cible, son résultat se juge comme celui d'un appel inconnu.
        nom = nom_canonique(nom, prefixe)
        return inconnus if nom == _OTO_CALL else _a_retirer_nom(nom)

    def a_retirer(i: Any) -> bool:
        cibles = vises.get(str(i) if i is not None else "")
        if not cibles:
            return inconnus
        return any(_a_retirer_nom(o) for o in cibles)

    return retirer(segment, a_retirer, nom_a_retirer=_reponse_a_retirer)
