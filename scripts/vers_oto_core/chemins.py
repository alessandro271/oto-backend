"""Les chemins d'arrivée : le segment qu'oto-core tire d'un nom, et son unicité entre frères.

L'import d'oto-core tire le chemin d'un nœud du nom de son fichier (`slugOf(nom, 60)`,
`schemas/nodes.ts`) et ignore le second de deux frères au même segment. La conversion
calcule donc ces segments comme lui, et rend chaque segment unique parmi ses frères
avant d'écrire : aucun nœud n'est perdu à l'import pour une collision de noms.
"""
from __future__ import annotations

import re
import unicodedata

# `SEGMENT_MAX` et `UNTITLED_SEGMENT` d'oto-core (`server/nodes/segments.ts`).
SEGMENT_MAX = 60
SANS_TITRE = "sans_titre"


def couper_au_mot(slug: str, maximum: int) -> str:
    """`cutAtWord` : coupé après son dernier mot entier, sans `_` en fin."""
    coupe = slug[:maximum]
    dernier = coupe.rfind("_") if len(slug) > maximum and slug[maximum] != "_" else -1
    return (coupe[:dernier] if dernier > 0 else coupe).rstrip("_")


def slug_de(texte: str, maximum: int = SEGMENT_MAX) -> str:
    """`slugOf` d'oto-core : sans accents, en minuscules, tout hors `[a-z0-9]` devient `_`."""
    texte = re.sub("œ", "oe", texte, flags=re.IGNORECASE)
    texte = re.sub("æ", "ae", texte, flags=re.IGNORECASE)
    texte = unicodedata.normalize("NFD", texte)
    texte = re.sub("[̀-ͯ]", "", texte).lower()
    texte = re.sub("[^a-z0-9]+", "_", texte)
    return couper_au_mot(re.sub("^_+", "", texte), maximum)


def segment_de(nom: str) -> str:
    """Le segment qu'oto-core tire d'un nom de fichier ou de dossier."""
    return slug_de(nom) or SANS_TITRE


def nom_de_fichier(titre: str) -> str:
    """Un titre rendu sûr comme nom d'entrée de ZIP : ni `/`, ni `\\`, ni point en tête,
    ni caractère de contrôle. Il reste lisible : un tableau importé prend ce nom pour titre."""
    propre = " ".join(re.sub(r"[\x00-\x1f\x7f/\\]+", " - ", titre).split()).lstrip(".").strip()
    return propre[:200] or SANS_TITRE


class Freres:
    """Les segments déjà pris sous un même parent ; `prendre` rend un segment libre."""

    def __init__(self) -> None:
        self._pris: set[str] = set()

    def prendre(self, segment: str) -> str:
        libre, rang = segment, 2
        while libre in self._pris:
            suffixe = f"_{rang}"
            libre = couper_au_mot(segment, SEGMENT_MAX - len(suffixe)) + suffixe
            rang += 1
        self._pris.add(libre)
        return libre

    def prendre_titre(self, titre: str) -> tuple[str, str]:
        """Un nom de fichier lisible tiré d'un titre, et son segment, libre parmi les frères :
        en collision, le nom prend « (2) », « (3) »… pour que le segment qu'oto-core en
        tirera soit celui qui est réservé ici."""
        base = nom = nom_de_fichier(titre)
        rang = 2
        while segment_de(nom) in self._pris:
            # La base est raccourcie jusqu'à ce que son segment laisse la place du rang :
            # sinon la coupe à 60 caractères mangerait le suffixe, et la boucle ne finirait pas.
            court = base
            while len(slug_de(court, 10_000)) > SEGMENT_MAX - 6 and len(court) > 1:
                court = court[:-1]
            nom = f"{court.rstrip()} ({rang})"
            rang += 1
        segment = segment_de(nom)
        self._pris.add(segment)
        return nom, segment
