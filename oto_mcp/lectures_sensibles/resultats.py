"""Retirer d'un échange ENREGISTRÉ le résultat d'un outil servi sans conservation.

Deux formes d'échange sont enregistrées : le fil d'un run (le segment brut du fournisseur
de modèle, `run_messages.provider_raw`) et la conversation de l'agent intégré
(`copilot_threads`). Le résultat y est remplacé par `MARQUEUR` ; l'appel lui-même (nom,
succès) reste lisible. Ce module est PUR : il ne lit que ce qu'on lui passe, et dit d'un
outil s'il est servi sans conservation par la fonction qu'on lui donne.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Optional

#: Ce qui reste à la place d'un résultat retiré.
MARQUEUR = "[result not kept: this tool's results are not stored]"

_OTO_CALL = "oto_call"
#: Profondeur maximale d'un segment parcouru (un message, ses blocs, leur contenu).
_PROFONDEUR = 8


def nom_nu(nom: Any) -> str:
    """Le nom d'un outil sans le préfixe d'un client MCP (`mcp__<serveur>__<outil>`)."""
    nom = str(nom or "")
    return nom.rsplit("__", 1)[-1] if nom.startswith("mcp__") else nom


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


def appels(segment: Any, profondeur: int = _PROFONDEUR) -> list[tuple[str, str]]:
    """Les appels d'outil d'un segment : `(id, outil visé)`, la cible d'un `oto_call`
    dépliée. Deux formes : un bloc `tool_use` (`name`, `input`) et un appel de fonction
    (`function: {name, arguments}`)."""
    out: list[tuple[str, str]] = []
    if profondeur <= 0:
        return out
    if isinstance(segment, list):
        for v in segment:
            out.extend(appels(v, profondeur - 1))
        return out
    if not isinstance(segment, dict):
        return out
    if segment.get("type") == "tool_use":
        nom, args = nom_nu(segment.get("name")), _arguments(segment.get("input"))
        out.append((str(segment.get("id") or ""),
                    nom_nu(args.get("name")) if nom == _OTO_CALL else nom))
    elif isinstance(segment.get("function"), dict):
        f = segment["function"]
        nom, args = nom_nu(f.get("name")), _arguments(f.get("arguments"))
        out.append((str(segment.get("id") or ""),
                    nom_nu(args.get("name")) if nom == _OTO_CALL else nom))
    for k, v in segment.items():
        if k not in ("input", "function") and isinstance(v, (dict, list)):
            out.extend(appels(v, profondeur - 1))
    return out


def marqueur(contenu: Any) -> str:
    """`MARQUEUR`, suivi de la taille du résultat servi (en caractères) : ce qui se
    garde d'un résultat retiré, c'est qu'il a existé et combien il pesait."""
    texte = contenu if isinstance(contenu, str) \
        else json.dumps(contenu, ensure_ascii=False, default=str)
    return f"{MARQUEUR} ({len(texte)} characters served)"


def a_des_resultats(segment: Any, profondeur: int = _PROFONDEUR) -> bool:
    """Le segment porte-t-il un résultat d'outil (un bloc `tool_result` ou un message
    `role: tool`), quel que soit le rôle sous lequel on l'écrit ?"""
    if profondeur <= 0:
        return False
    if isinstance(segment, list):
        return any(a_des_resultats(v, profondeur - 1) for v in segment)
    if not isinstance(segment, dict):
        return False
    if segment.get("type") == "tool_result" or (
            segment.get("role") == "tool" and "content" in segment):
        return True
    return any(a_des_resultats(v, profondeur - 1) for v in segment.values()
               if isinstance(v, (dict, list)))


def retirer(segment: Any, a_retirer: Callable[[Any], bool],
            profondeur: int = _PROFONDEUR) -> Any:
    """Une copie de `segment` où le contenu de chaque résultat d'outil dont l'identifiant
    satisfait `a_retirer` est le marqueur (`marqueur`) : un bloc `tool_result` (`tool_use_id`) ou un
    message `role: tool` (`tool_call_id`)."""
    if profondeur <= 0:
        return segment
    if isinstance(segment, list):
        return [retirer(v, a_retirer, profondeur - 1) for v in segment]
    if not isinstance(segment, dict):
        return segment
    if segment.get("type") == "tool_result":
        return {**segment, "content": marqueur(segment.get("content"))} \
            if a_retirer(segment.get("tool_use_id")) else segment
    if segment.get("role") == "tool" and "content" in segment:
        return {**segment, "content": marqueur(segment.get("content"))} \
            if a_retirer(segment.get("tool_call_id")) else segment
    return {k: retirer(v, a_retirer, profondeur - 1) for k, v in segment.items()}


def retirer_de(segment: Any, appels_connus: Iterable[Any],
               sans_conservation: Callable[[str], bool], *, inconnus: bool) -> Any:
    """`segment` sans les résultats des appels, lus dans `appels_connus`, dont l'outil visé
    est servi sans conservation. `inconnus` : retirer aussi le résultat d'un appel qu'on ne
    retrouve pas (on ne garde pas ce qu'on ne sait pas nommer)."""
    vises = {i: outil for seg in appels_connus for i, outil in appels(seg)}

    def a_retirer(i: Any) -> bool:
        if i not in vises:
            return inconnus
        return not vises[i] or sans_conservation(vises[i])

    return retirer(segment, a_retirer)
