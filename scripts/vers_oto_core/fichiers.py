"""Les fichiers bruts des projets convertis, téléchargés dans un dossier local prêt à déposer.

Oto-core n'est pas un stockage : les fichiers bruts ne vont pas dans l'arbre. `preparer`
les télécharge, en lecture seule, dans `<dossier>/<id>-<slug-du-projet>/<nom>`, la même
arborescence que les inventaires des pages annoncent sous la racine des fichiers. Le
script ne dépose rien : le dépôt est un geste à part, fait plus tard par une personne.

Chaque fichier se lit par le lien signé et temporaire que la source sert (redemandé juste
avant, sur la face REST). Ce lien vise le stockage, pas l'instance : aucun jeton ne lui est
envoyé. Un fichier déjà là à la bonne taille n'est pas relu (la préparation se reprend) ;
un fichier dont la taille reçue n'est pas celle annoncée n'est pas gardé, et va aux
`bloquants` du rapport, comme un lien absent ou un téléchargement refusé.

À côté du dossier, `<dossier>.manifeste.tsv` liste chaque chemin et sa taille attendue :
de quoi vérifier le dépôt fichier par fichier.
"""
from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from .correspondance import FichierPrevu
from .rapport import Rapport

_BLOC = 1 << 20


def _telecharger(url: str, cible: Path, ouvrir) -> int:
    """Les octets de `url` écrits dans `cible` (par un fichier temporaire voisin) ; leur nombre."""
    temporaire = cible.with_name(f".{cible.name}.partiel")
    recus = 0
    try:
        with ouvrir(urllib.request.Request(url, method="GET"), timeout=120) as reponse, \
                open(temporaire, "wb") as sortie:
            while bloc := reponse.read(_BLOC):
                sortie.write(bloc)
                recus += len(bloc)
        os.replace(temporaire, cible)
        return recus
    finally:
        temporaire.unlink(missing_ok=True)


def preparer(prevus: list[FichierPrevu], dossier: Path, adresse: Callable[[int, int], Optional[str]],
             rapport: Rapport, ouvrir=urllib.request.urlopen) -> None:
    """Les fichiers prévus téléchargés sous `dossier` ; le rapport reçoit comptes et tailles."""
    dossier = Path(dossier).resolve()
    dossier.mkdir(parents=True, exist_ok=True)
    comptes = {"prevus": len(prevus), "telecharges": 0, "deja_la": 0, "echecs": 0, "octets": 0,
               "octets_attendus": sum(p.fichier.taille for p in prevus)}
    manifeste = []
    for prevu in prevus:
        ids = {"projet": prevu.projet_id, "fichier": prevu.fichier.id}
        cible = (dossier / prevu.chemin).resolve()
        if dossier not in cible.parents:
            raise ValueError(f"le fichier {prevu.fichier.id} sortirait du dossier préparé")
        cible.parent.mkdir(parents=True, exist_ok=True)
        manifeste.append(f"{prevu.chemin}\t{prevu.fichier.taille}")
        if cible.is_file() and cible.stat().st_size == prevu.fichier.taille:
            comptes["deja_la"] += 1
            comptes["octets"] += prevu.fichier.taille
            continue
        url = adresse(prevu.projet_id, prevu.fichier.id)
        if not url:
            rapport.bloquer("fichier_sans_adresse", **ids)
            comptes["echecs"] += 1
            continue
        if urllib.parse.urlsplit(url).scheme != "https":
            rapport.bloquer("fichier_adresse_non_https", **ids)
            comptes["echecs"] += 1
            continue
        try:
            recus = _telecharger(url, cible, ouvrir)
        except urllib.error.HTTPError as erreur:
            rapport.bloquer("fichier_non_telecharge", http=erreur.code, **ids)
            comptes["echecs"] += 1
            continue
        except (urllib.error.URLError, OSError) as erreur:
            rapport.bloquer("fichier_non_telecharge", erreur=type(erreur).__name__, **ids)
            comptes["echecs"] += 1
            continue
        if recus != prevu.fichier.taille:
            cible.unlink()
            rapport.bloquer("fichier_taille_differente", attendu=prevu.fichier.taille, recu=recus, **ids)
            comptes["echecs"] += 1
            continue
        comptes["telecharges"] += 1
        comptes["octets"] += recus
    dossier.with_name(f"{dossier.name}.manifeste.tsv").write_text("\n".join(manifeste) + "\n", encoding="utf-8")
    rapport.fichiers = comptes
