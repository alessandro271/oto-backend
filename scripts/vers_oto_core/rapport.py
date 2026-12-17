"""Le rapport d'une conversion : des comptes et des identifiants d'oto 1, jamais un contenu.

Il se lit seul, sans l'arbre : ce qui a été converti, transformé, laissé, et ce que
l'import refuserait (`bloquants`). Ni titre, ni texte, ni valeur de cellule n'y entre :
il peut être gardé et transmis quand le contenu du projet ne le peut pas.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

# Ce qu'aucune conversion vers ce format ne transporte, quel que soit le projet.
PERTES_DE_CONSTRUCTION = (
    "versions des pages et des procédures (seul l'état courant part)",
    "commentaires des pages, des lignes et des procédures",
    "auteurs, propriétaires, dates de création et de modification, vérifications",
    "historique et origine des cellules, preuves (couches comment/link), vides justifiés",
    "contraintes des colonnes (énumérations, requis, motifs, cycle de vie, file de travail), types redéduits des valeurs",
    "ordre des pages entre sœurs (l'arbre importé se range par chemin)",
    "genre des pages (doc, note, source) : toutes deviennent des pages",
    "partages, liens publics, publication MCP, slots et liens de connecteurs du projet",
    "octets des fichiers bruts (une page en garde l'inventaire et l'emplacement prévu ; `--fichiers` les prépare à part)",
    "pages archivées (non lues)",
)


@dataclass
class Rapport:
    projets: list[int] = field(default_factory=list)
    comptes: Counter = field(default_factory=Counter)
    bloquants: list[dict[str, Any]] = field(default_factory=list)
    laisses: list[dict[str, Any]] = field(default_factory=list)
    zip: dict[str, int] = field(default_factory=dict)
    espace: str = ""
    partages_perdus: list[dict[str, Any]] = field(default_factory=list)
    fichiers: dict[str, int] = field(default_factory=dict)

    def bloquer(self, motif: str, **ids: Any) -> None:
        self.bloquants.append({"motif": motif, **ids})

    def laisser(self, motif: str, **ids: Any) -> None:
        self.laisses.append({"motif": motif, **ids})

    def partage_perdu(self, projet: int, partage: dict[str, Any]) -> None:
        """Un partage sortant : oto-core n'en reçoit rien, il est à refaire à la main."""
        self.partages_perdus.append({"projet": projet, **partage, "issue": "perdu à l'import"})

    def en_dict(self) -> dict[str, Any]:
        return {
            "espace": self.espace,
            "projets": self.projets,
            "comptes": dict(sorted(self.comptes.items())),
            "laisses": self.laisses,
            "bloquants": self.bloquants,
            "zip": self.zip,
            "fichiers": self.fichiers,
            "partages_perdus": self.partages_perdus,
            "pertes_de_construction": list(PERTES_DE_CONSTRUCTION),
        }

    def en_json(self) -> str:
        return json.dumps(self.en_dict(), ensure_ascii=False, indent=2)

    def en_texte(self) -> str:
        c = self.comptes
        lignes = [
            f"Espace : {self.espace or '(un seul)'} ; projets : {', '.join(map(str, self.projets))}",
            f"Nœuds : {c['noeud']} ({c['page']} pages dont {c['page_source']} sources, "
            f"{c['dossier']} dossiers, {c['procedure']} procédures, {c['tableau']} tableaux)",
            f"Lignes : {c['ligne']} ; colonnes : {c['colonne']}",
            f"Fichiers inventoriés : {c['fichier_inventorie']} ({c['octets_fichiers_inventories']} octets)"
            + (f" ; téléchargés : {self.fichiers.get('telecharges', 0)} ({self.fichiers.get('octets', 0)} octets)"
               if self.fichiers else ""),
            f"ZIP : {self.zip.get('octets', 0)} octets, {self.zip.get('octets_decompresses', 0)} décompressés",
            "Comptes : " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())),
        ]
        lignes += [f"Laissé : {json.dumps(x, ensure_ascii=False)}" for x in self.laisses]
        lignes += [f"Partage perdu à l'import : {json.dumps(x, ensure_ascii=False)}" for x in self.partages_perdus]
        lignes += [f"BLOQUANT : {json.dumps(x, ensure_ascii=False)}" for x in self.bloquants]
        return "\n".join(lignes)
