"""Les liens d'un corps de page réécrits vers les chemins de l'arbre importé.

Oto 1 lie une page par son TITRE (`[[Titre exact]]`), par son adresse dans le tableau de
bord (`https://<hôte>/projects/<p>?doc=<id>`, `doc:<id>`, `/docs/<id>`), un tableau par
son adresse (`https://<hôte>/data/<n>`) ou par un bloc vivant (```` ```oto-data ````), et
une procédure cite ses outils et ses slots par des balises (`<tool:…>`, `<slot:…>`).
Oto-core lie par CHEMIN (`[[chemin|libellé]]`), affiche un tableau vivant par un bloc
```` ```reference ````, et ne connaît pas ces balises. Chaque forme est réécrite quand sa
cible est dans l'arbre, et comptée dans tous les cas ; rien n'est réécrit dans le code
(bloc ou span), sauf le bloc `oto-data`, dont c'est la forme.
"""
from __future__ import annotations

import re
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

# `LABEL_MAX` d'oto-core (`schemas/link-syntax.ts`).
LIBELLE_MAX = 200


def titre_normalise(titre: str) -> str:
    """La comparaison de titres d'oto 1 : sans casse ni blancs de bord."""
    return " ".join(titre.split()).casefold()


@dataclass
class Cibles:
    """Ce qu'un lien peut viser dans l'arbre, vu d'un projet : ses propres titres d'abord."""
    titres_locaux: dict[str, list[str]] = field(default_factory=dict)
    titres_globaux: dict[str, list[str]] = field(default_factory=dict)
    docs: dict[int, str] = field(default_factory=dict)
    tableaux: dict[int, str] = field(default_factory=dict)
    noms_tableaux: dict[str, str] = field(default_factory=dict)
    slots: dict[str, str] = field(default_factory=dict)
    hote: Optional[str] = None

    def titre(self, titre: str) -> tuple[Optional[str], str]:
        """Le chemin d'un titre, et ce qui s'est passé : `relie`, `ambigu` ou `sans_cible`."""
        cle = titre_normalise(titre)
        for table in (self.titres_locaux, self.titres_globaux):
            chemins = table.get(cle) or []
            if len(chemins) == 1:
                return chemins[0], "relie"
            if len(chemins) > 1:
                return None, "ambigu"
        return None, "sans_cible"


def _lien(chemin: str, libelle: str) -> str:
    libelle = " ".join(libelle.replace("]]", "] ]").split())[:LIBELLE_MAX]
    return f"[[{chemin}|{libelle}]]" if libelle else f"[[{chemin}]]"


def _motif(hote: Optional[str]) -> re.Pattern[str]:
    h = re.escape(hote) if hote else r"(?!)"
    adresse = (rf"(?:https?://{h}/projects/\d+\?(?:[^\s)\]>]*&)?doc=\d+[^\s)\]>]*"
               rf"|https?://{h}/docs/\d+|https?://{h}/data/\d+[^\s)\]>]*)")
    return re.compile(
        r"(?P<wiki>\[\[(?P<interne>[^\]\n]+)\]\])"
        r"|(?P<md>(?P<image>!)?\[(?P<texte>[^\]\n]*)\]\((?P<url>[^)\s]+)\))"
        rf"|(?P<nue><?(?P<adresse>{adresse})>?)"
        r"|(?P<outil><tool:(?P<nom_outil>[A-Za-z0-9_.-]+)>)"
        r"|(?P<slot><slot:(?P<nom_slot>[A-Za-z0-9_.-]+)>)"
    )


def _cible_adresse(url: str, cibles: Cibles) -> tuple[Optional[str], str]:
    """Le chemin que vise une adresse d'oto 1, et son genre (`doc`, `tableau`), ou `(None, "")`."""
    relative = re.match(r"^(?:doc:|/docs/)(\d+)$", url)
    if relative:
        return cibles.docs.get(int(relative.group(1))), "doc"
    if not cibles.hote or urllib.parse.urlsplit(url).hostname != cibles.hote:
        return None, ""
    doc = re.search(r"(?:[?&]doc=|/docs/)(\d+)", url)
    if doc:
        return cibles.docs.get(int(doc.group(1))), "doc"
    tableau = re.search(r"/data/(\d+)", url)
    if tableau:
        return cibles.tableaux.get(int(tableau.group(1))), "tableau"
    return None, ""


def _segment(texte: str, cibles: Cibles, comptes: Counter, motif: re.Pattern[str]) -> str:
    def remplacer(m: re.Match[str]) -> str:
        if m.group("wiki"):
            interne = m.group("interne")
            titre, _, libelle = interne.partition("|")
            chemin, issue = cibles.titre(titre)
            comptes[f"lien_titre_{issue}"] += 1
            return _lien(chemin, libelle or titre) if chemin else (libelle or titre)
        if m.group("md"):
            url = m.group("url")
            chemin, genre = _cible_adresse(url, cibles)
            if m.group("image"):
                if cibles.hote and urllib.parse.urlsplit(url).hostname == cibles.hote:
                    comptes["image_oto_non_transferee"] += 1
                return m.group(0)
            if not genre:
                return m.group(0)
            comptes[f"lien_{genre}_{'relie' if chemin else 'hors_import'}"] += 1
            return _lien(chemin, m.group("texte")) if chemin else m.group(0)
        if m.group("nue"):
            chemin, genre = _cible_adresse(m.group("adresse"), cibles)
            comptes[f"lien_{genre or 'adresse'}_{'relie' if chemin else 'hors_import'}"] += 1
            return f"[[{chemin}]]" if chemin else m.group(0)
        if m.group("outil"):
            comptes["balise_outil"] += 1
            return f"`{m.group('nom_outil')}`"
        nom = m.group("nom_slot")
        chemin = cibles.slots.get(nom)
        comptes[f"balise_slot_{'reliee' if chemin else 'sans_cible'}"] += 1
        return _lien(chemin, nom) if chemin else f"`{nom}`"

    return motif.sub(remplacer, texte)


def _hors_code(ligne: str, cibles: Cibles, comptes: Counter, motif: re.Pattern[str]) -> str:
    """Une ligne réécrite hors de ses spans de code (une suite d'accents graves ouvre un span
    que ferme la suite suivante de même longueur)."""
    sortie, curseur = [], 0
    suites = [(m.start(), m.end()) for m in re.finditer(r"`+", ligne)]
    i = 0
    while i < len(suites):
        debut, fin = suites[i]
        fermeture = next((j for j in range(i + 1, len(suites))
                          if suites[j][1] - suites[j][0] == fin - debut), None)
        if fermeture is None:
            i += 1
            continue
        sortie.append(_segment(ligne[curseur:debut], cibles, comptes, motif))
        sortie.append(ligne[debut:suites[fermeture][1]])
        curseur = suites[fermeture][1]
        i = fermeture + 1
    sortie.append(_segment(ligne[curseur:], cibles, comptes, motif))
    return "".join(sortie)


_OUVERTURE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")


def reecrire(markdown: str, cibles: Cibles, comptes: Counter) -> str:
    """Le corps d'oto 1 rendu dans la syntaxe de liens d'oto-core ; `comptes` reçoit chaque issue."""
    motif = _motif(cibles.hote)
    lignes = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sortie: list[str] = []
    i = 0
    while i < len(lignes):
        ouverture = _OUVERTURE.match(lignes[i])
        if not ouverture:
            sortie.append(_hors_code(lignes[i], cibles, comptes, motif))
            i += 1
            continue
        clotures = ouverture.group(2)
        info = ouverture.group(3).strip().split(" ")[0] if ouverture.group(3).strip() else ""
        fin = next((j for j in range(i + 1, len(lignes))
                    if re.match(rf"^ {{0,3}}{re.escape(clotures[0])}{{{len(clotures)},}}\s*$", lignes[j])), None)
        if fin is None:
            sortie.extend(lignes[i:])
            break
        bloc = lignes[i:fin + 1]
        if info == "oto-data":
            ref = next((ligne.strip() for ligne in bloc[1:-1] if ligne.strip()), "")
            chemin = cibles.tableaux.get(int(ref)) if ref.isdigit() else cibles.noms_tableaux.get(ref)
            comptes[f"oto_data_{'relie' if chemin else 'sans_cible'}"] += 1
            if chemin:
                bloc = ["```reference", chemin, "```"]
        sortie.extend(bloc)
        i = fin + 1
    return "\n".join(sortie)
