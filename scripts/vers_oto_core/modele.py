"""Le projet lu, tel que la conversion le prend : rien d'une source ni d'un format ici."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class Page:
    """Une page (`oto_doc`) : `genre` vaut `doc`, `note` ou `source`."""
    id: int
    parent_id: Optional[int]
    titre: str
    genre: str
    description: Optional[str]
    position: Optional[float]
    corps: str


@dataclass(frozen=True)
class Fichier:
    """Un fichier brut du projet : ses métadonnées. Ses octets ne vont pas dans l'arbre ;
    `adresse` est le lien signé et temporaire que la source a servi avec la liste."""
    id: int
    nom: str
    mime: str
    taille: int
    titre: Optional[str]
    description: Optional[str]
    adresse: Optional[str] = None


@dataclass(frozen=True)
class Tableau:
    """Un tableau lié au projet : son schéma déclaré (`champs`, `cle`) et ses lignes
    telles que la source les sert, couches imbriquées (`{"valeur": …, "comment": …}`)."""
    ns_id: int
    nom: str
    libelle: Optional[str]
    slot: Optional[str]
    cle: Optional[str]
    champs: list[dict[str, Any]]
    lignes: list[dict[str, Any]]
    partage: bool


@dataclass(frozen=True)
class Procedure:
    """Une procédure liée au projet ; `ref` est l'identifiant stable du lien."""
    ref: str
    slug: str
    titre: str
    description: Optional[str]
    version: Optional[int]
    corps: str
    partage: bool


@dataclass(frozen=True)
class Liens:
    """Ce qu'un projet lie, sans son contenu : de quoi savoir quel projet pose un tableau
    ou une procédure que plusieurs projets lient. `tableaux` : `(numéro, nom)`."""
    projet_id: int
    org_id: Optional[int]
    tableaux: list[tuple[int, str]]
    procedures: list[str]


@dataclass(frozen=True)
class Projet:
    id: int
    nom: str
    brief: str
    hote: Optional[str]
    pages: list[Page]
    fichiers: list[Fichier]
    tableaux: list[Tableau]
    procedures: list[Procedure]
    # Ce que les liens du projet portent sans équivalent : leur genre et leur cible.
    liens_morts: list[str] = field(default_factory=list)
    liens_sans_equivalent: list[str] = field(default_factory=list)
    # Le slot d'un lien → ce qu'il désigne : `("tableau", ns_id)`.
    slots: dict[str, tuple[str, int]] = field(default_factory=dict)
    # L'org qui possède le projet (celle de contexte, pour un projet personnel).
    org_id: Optional[int] = None
    # Les partages sortants du projet et de ce qu'il porte : `{"objet": "projet"|"page"|
    # "tableau", "objet_id": …, "vers": "org"|"personne"|"public", "cible": …}`.
    partages: list[dict[str, Any]] = field(default_factory=list)
    # Faux quand la source n'a pas servi les partages : le rapport le dit, sans rien conclure.
    partages_lus: bool = True
    # Les tableaux liés que la répartition exclut : nommés, jamais lus.
    tableaux_exclus: list[int] = field(default_factory=list)
