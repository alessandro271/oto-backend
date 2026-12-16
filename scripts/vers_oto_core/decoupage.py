"""Une page trop longue pour oto-core découpée en sous-pages, sans rien couper du texte.

Oto-core borne une page à `PAGE_MAX` caractères et `BLOCKS_MAX` blocs. Une page qui les
passerait est découpée par ses titres : au plus haut niveau qui la coupe en plusieurs
sections, chaque section devient une sous-page (titrée de son titre), découpée à son
tour si elle reste trop longue. Une partie sans titre se découpe entre ses paragraphes,
un paragraphe trop long entre ses lignes, une ligne trop longue entre ses mots ; un bloc
de code coupé est refermé puis rouvert à l'identique. Mis bout à bout, les morceaux
redonnent tout le texte.

Les cibles restent en deçà des bornes (`CARACTERES_CIBLE`, `BLOCS_CIBLE`) : la réécriture
des liens allonge un peu le texte, et le compte de blocs ci-dessous est une estimation
par excès (chaque élément de liste, chaque ligne de tableau compte pour un).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CARACTERES_CIBLE = 240_000
BLOCS_CIBLE = 800

_TITRE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_CLOTURE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_DEBUT_DE_BLOC = re.compile(r"^ {0,3}(?:[-*+] |\d+[.)] |>|\||#{1,6} )")


@dataclass
class Morceau:
    """Une page : son corps et, quand elle a été découpée, ses sous-pages dans l'ordre."""
    titre: str
    corps: str
    enfants: list["Morceau"] = field(default_factory=list)


def _ferme(ligne: str, ouverte: str) -> bool:
    """La ligne clôt-elle le bloc de code ouvert par `ouverte` (même signe, au moins aussi long) ?"""
    m = _CLOTURE.match(ligne)
    return bool(m and m.group(1)[0] == ouverte[0] and len(m.group(1)) >= len(ouverte)
                and not ligne.strip()[len(m.group(1)):].strip())


def _hors_code(lignes: list[str]) -> list[bool]:
    """Pour chaque ligne : est-elle hors d'un bloc de code (ses clôtures en font partie) ?"""
    sortie, ouverte = [], None
    for ligne in lignes:
        if ouverte is not None:
            sortie.append(False)
            if _ferme(ligne, ouverte):
                ouverte = None
            continue
        m = _CLOTURE.match(ligne)
        sortie.append(m is None)
        if m:
            ouverte = m.group(1)
    return sortie


def blocs_estimes(markdown: str) -> int:
    compte, ouverte, precedente_vide = 0, None, True
    for ligne in markdown.split("\n"):
        if ouverte is not None:
            if _ferme(ligne, ouverte):
                ouverte, precedente_vide = None, False
            continue
        m = _CLOTURE.match(ligne)
        if m:
            compte, ouverte = compte + 1, m.group(1)
            continue
        vide = not ligne.strip()
        if not vide and (precedente_vide or _DEBUT_DE_BLOC.match(ligne)):
            compte += 1
        precedente_vide = vide
    return compte


def tient(markdown: str) -> bool:
    return len(markdown) <= CARACTERES_CIBLE and blocs_estimes(markdown) <= BLOCS_CIBLE


def _sections(markdown: str) -> tuple[str, list[tuple[str, str]]] | None:
    """L'introduction et les sections du plus haut niveau de titre qui coupe la page en
    deux sections au moins, ou `None` s'il n'y en a pas."""
    lignes = markdown.split("\n")
    hors = _hors_code(lignes)
    titres = [(i, _TITRE.match(ligne)) for i, (ligne, dehors) in enumerate(zip(lignes, hors)) if dehors]
    titres = [(i, m) for i, m in titres if m]
    for niveau in range(1, 7):
        coupes = [(i, m.group(2).strip()) for i, m in titres if len(m.group(1)) == niveau]
        if len(coupes) >= 2 or (coupes and coupes[0][0] > 0 and "\n".join(lignes[:coupes[0][0]]).strip()):
            intro = "\n".join(lignes[:coupes[0][0]]).strip("\n")
            sections = []
            for rang, (debut, titre) in enumerate(coupes):
                fin = coupes[rang + 1][0] if rang + 1 < len(coupes) else len(lignes)
                sections.append((titre, "\n".join(lignes[debut + 1:fin]).strip("\n")))
            return intro, sections
    return None


def _unites(markdown: str) -> list[str]:
    """Les paragraphes (séparés par une ligne vide hors code), chaque bloc de code entier."""
    lignes = markdown.split("\n")
    hors = _hors_code(lignes)
    unites, courante = [], []
    for ligne, dehors in zip(lignes, hors):
        if dehors and not ligne.strip():
            if courante:
                unites.append("\n".join(courante))
                courante = []
            continue
        courante.append(ligne)
    if courante:
        unites.append("\n".join(courante))
    return unites


def _couper_ligne(ligne: str, maximum: int) -> list[str]:
    morceaux = []
    while len(ligne) > maximum:
        coupe = ligne.rfind(" ", 0, maximum)
        coupe = coupe if coupe > maximum // 2 else maximum
        morceaux.append(ligne[:coupe])
        ligne = ligne[coupe:]
    return morceaux + [ligne]


def _couper_unite(unite: str, maximum: int) -> list[str]:
    """Une unité trop longue, coupée entre ses lignes ; un bloc de code garde sa clôture."""
    lignes = unite.split("\n")
    ouverture = _CLOTURE.match(lignes[0])
    fence = None
    if ouverture and len(lignes) >= 2 and _CLOTURE.match(lignes[-1]):
        fence = (lignes[0], lignes[-1])
        lignes = lignes[1:-1]
        maximum -= len(fence[0]) + len(fence[1]) + 2
    paquets, courant, taille = [], [], 0
    for ligne in (m for l in lignes for m in _couper_ligne(l, maximum)):
        if courant and (taille + len(ligne) + 1 > maximum or len(courant) >= BLOCS_CIBLE):
            paquets.append(courant)
            courant, taille = [], 0
        courant.append(ligne)
        taille += len(ligne) + 1
    if courant:
        paquets.append(courant)
    if fence:
        return ["\n".join([fence[0], *p, fence[1]]) for p in paquets]
    return ["\n".join(p) for p in paquets]


def _par_paragraphes(markdown: str) -> list[str]:
    paquets, courant = [], []

    def taille(parts: list[str]) -> str:
        return "\n\n".join(parts)

    for unite in _unites(markdown):
        for morceau in ([unite] if tient(unite) else _couper_unite(unite, CARACTERES_CIBLE)):
            if courant and not tient(taille([*courant, morceau])):
                paquets.append(taille(courant))
                courant = []
            courant.append(morceau)
    if courant:
        paquets.append(taille(courant))
    return paquets


def decouper(titre: str, markdown: str) -> Morceau:
    """La page telle qu'elle tient dans oto-core : elle-même, ou découpée en sous-pages."""
    if tient(markdown):
        return Morceau(titre, markdown)
    coupe = _sections(markdown)
    if coupe is None:
        paquets = _par_paragraphes(markdown)
        return Morceau(titre, "", [Morceau(f"{titre} ({rang}/{len(paquets)})", p)
                                   for rang, p in enumerate(paquets, 1)])
    intro, sections = coupe
    enfants = [decouper(t, c) for t, c in sections]
    if not tient(intro):
        debut = decouper(f"{titre} (début)", intro)
        enfants.insert(0, debut)
        intro = ""
    return Morceau(titre, intro, enfants)
