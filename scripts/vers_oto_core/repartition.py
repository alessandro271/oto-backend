"""La répartition des projets entre les espaces d'arrivée, passée en paramètre.

Une conversion vise UN espace (`--espace`) ; la répartition dit où va chaque projet, et
donc quel projet pose un tableau ou une procédure que plusieurs projets lient : le
PREMIER qui le lie, dans l'ordre du fichier (les espaces dans l'ordre écrit, puis les
projets dans l'ordre de leur liste). Les autres projets reçoivent un lien vers lui ; s'il
est posé dans un autre espace, le rapport le dit.

Rien de ces listes n'est écrit dans le code : le fichier est fourni par l'appelant.

    {
      "espaces": {"a": [12, 40], "b": [7, 9, 31], "b-prive": [55]},
      "procedures_non_liees": "b",
      "tableaux_exclus": [470],
      "motifs_tableaux_exclus": ["archive-*"],
      "hors_org_admis": {"40": 168},
      "procedures_par_id": {"b": [1246]}
    }

- `espaces` : chaque projet converti, une seule fois ; un projet absent n'est pas converti ;
- `procedures_non_liees` : l'espace qui reçoit, dans un dossier « Procédures » à sa
  racine, les procédures de l'org qu'aucun projet ne lie ;
- `tableaux_exclus`, `motifs_tableaux_exclus` (motifs de nom, à la `fnmatch`) : les
  tableaux qui ne s'importent pas ;
- `hors_org_admis` : un projet d'une autre org que celle de la conversion est exclu, sauf
  s'il est nommé ici avec son org (c'est l'org sous laquelle il se lit) ;
- `procedures_par_id` : des procédures hors de la liste de l'org (d'équipe, par exemple),
  lues par leur id stable et posées avec les procédures non liées de l'espace nommé.

Un tableau exclu n'est jamais lu : le rapport le nomme seulement.
"""
from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .modele import Liens


class RepartitionInvalide(ValueError):
    """Le fichier de répartition ne dit pas une répartition sans ambiguïté."""


@dataclass(frozen=True)
class Repartition:
    espaces: dict[str, list[int]]
    procedures_non_liees: Optional[str] = None
    tableaux_exclus: frozenset[int] = frozenset()
    motifs_tableaux_exclus: tuple[str, ...] = ()
    hors_org_admis: dict[int, int] = field(default_factory=dict)
    procedures_par_id: dict[str, list[int]] = field(default_factory=dict)

    def ordre(self) -> list[int]:
        return [pid for projets in self.espaces.values() for pid in projets]

    def espace_de(self, projet_id: int) -> str:
        for nom, projets in self.espaces.items():
            if projet_id in projets:
                return nom
        raise KeyError(projet_id)

    def tableau_exclu(self, ns: int, nom: str) -> bool:
        return ns in self.tableaux_exclus or any(fnmatch.fnmatchcase(nom, m) for m in self.motifs_tableaux_exclus)

    def org_de_lecture(self, projet_id: int, org: int) -> int:
        return self.hors_org_admis.get(projet_id, org)

    def sans(self, retires: set[int]) -> "Repartition":
        """La même répartition, ces projets retirés (un projet d'une autre org non admis)."""
        return Repartition(
            espaces={nom: [p for p in projets if p not in retires] for nom, projets in self.espaces.items()},
            procedures_non_liees=self.procedures_non_liees, tableaux_exclus=self.tableaux_exclus,
            motifs_tableaux_exclus=self.motifs_tableaux_exclus,
            hors_org_admis={p: o for p, o in self.hors_org_admis.items() if p not in retires},
            procedures_par_id=self.procedures_par_id)


def une_seule(projets: list[int], nom: str = "") -> Repartition:
    """La répartition implicite : tous les projets donnés, dans un seul espace."""
    return Repartition(espaces={nom: list(projets)})


def charger(chemin: Path) -> Repartition:
    brut = json.loads(Path(chemin).read_text(encoding="utf-8"))
    connues = {"espaces", "procedures_non_liees", "tableaux_exclus", "motifs_tableaux_exclus", "hors_org_admis",
               "procedures_par_id"}
    if set(brut) - connues:
        raise RepartitionInvalide(f"clés inconnues : {sorted(set(brut) - connues)}")
    espaces = brut.get("espaces")
    if not isinstance(espaces, dict) or not espaces:
        raise RepartitionInvalide("`espaces` : au moins un espace et sa liste de projets")
    vus: dict[int, str] = {}
    propres: dict[str, list[int]] = {}
    for nom, projets in espaces.items():
        if not isinstance(projets, list) or not all(isinstance(p, int) for p in projets):
            raise RepartitionInvalide(f"espace {nom!r} : une liste de numéros de projets")
        for pid in projets:
            if pid in vus:
                raise RepartitionInvalide(f"projet {pid} dans deux espaces : {vus[pid]!r} et {nom!r}")
            vus[pid] = nom
        propres[nom] = list(projets)
    hote = brut.get("procedures_non_liees")
    if hote is not None and hote not in propres:
        raise RepartitionInvalide(f"`procedures_non_liees` : {hote!r} n'est pas un espace de la répartition")
    admis = {int(k): int(v) for k, v in (brut.get("hors_org_admis") or {}).items()}
    if set(admis) - set(vus):
        raise RepartitionInvalide(f"`hors_org_admis` nomme des projets hors répartition : {sorted(set(admis) - set(vus))}")
    par_id = brut.get("procedures_par_id") or {}
    if set(par_id) - set(propres) or not all(isinstance(i, int) for ids in par_id.values() for i in ids):
        raise RepartitionInvalide("`procedures_par_id` : des listes d'ids, sous des espaces de la répartition")
    return Repartition(
        espaces=propres, procedures_non_liees=hote, procedures_par_id={k: list(v) for k, v in par_id.items()},
        tableaux_exclus=frozenset(int(n) for n in brut.get("tableaux_exclus") or []),
        motifs_tableaux_exclus=tuple(brut.get("motifs_tableaux_exclus") or []),
        hors_org_admis=admis,
    )


@dataclass(frozen=True)
class Hote:
    """Le projet qui pose un objet lié par plusieurs projets, et son espace."""
    projet_id: int
    espace: str


def hotes(repartition: Repartition, liens: dict[int, Liens]) -> dict[tuple[str, str], Hote]:
    """`("tableau", "<n>")` ou `("procedure", "<ref>")` → le premier projet qui le lie.

    Un tableau exclu n'a pas d'hôte : il n'est posé nulle part. Un projet de la
    répartition dont les liens manquent lève : l'hôte d'un objet partagé en dépend."""
    sortie: dict[tuple[str, str], Hote] = {}
    for pid in repartition.ordre():
        if pid not in liens:
            raise RepartitionInvalide(f"les liens du projet {pid} manquent : l'hôte des objets partagés en dépend")
        espace = repartition.espace_de(pid)
        for ns, nom in liens[pid].tableaux:
            if not repartition.tableau_exclu(ns, nom):
                sortie.setdefault(("tableau", str(ns)), Hote(pid, espace))
        for ref in liens[pid].procedures:
            sortie.setdefault(("procedure", ref), Hote(pid, espace))
    return sortie
