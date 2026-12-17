"""Les entrées d'un arbre écrites en ZIP, et les bornes de l'import d'oto-core vérifiées.

Le ZIP est déterministe (entrées triées, date fixe) : deux conversions des mêmes réponses
donnent les mêmes octets, ce qui rend un import interrompu reprenable sur le même fichier.
"""
from __future__ import annotations

import io
import zipfile
from typing import Iterable

from .correspondance import Entree
from .rapport import Rapport

# Les bornes de `node.import_tree` (`schemas/tree-transfer.ts`, `server/transfer/formats.ts`).
NOEUDS_MAX = 2_000
OCTETS_MAX = 25 * 1024 * 1024
DECOMPRESSES_MAX = 100 * 1024 * 1024

_DATE = (2026, 1, 1, 0, 0, 0)


def ecrire_zip(entrees: Iterable[Entree], rapport: Rapport) -> bytes:
    """Le ZIP des entrées ; un dépassement de borne va aux `bloquants` du rapport."""
    tampon = io.BytesIO()
    decompresses = 0
    noms: set[str] = set()
    with zipfile.ZipFile(tampon, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for entree in sorted(entrees, key=lambda e: e.nom):
            if entree.nom in noms:
                raise ValueError(f"entrée en double dans l'arbre : {entree.nom}")
            noms.add(entree.nom)
            octets = entree.texte.encode("utf-8")
            decompresses += len(octets)
            info = zipfile.ZipInfo(entree.nom, date_time=_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, octets)
    donnees = tampon.getvalue()
    rapport.zip = {"entrees": len(noms), "octets": len(donnees), "octets_decompresses": decompresses}
    if len(noms) > NOEUDS_MAX:
        rapport.bloquer("trop_de_noeuds", noeuds=len(noms), maximum=NOEUDS_MAX)
    if len(donnees) > OCTETS_MAX:
        rapport.bloquer("zip_trop_lourd", octets=len(donnees), maximum=OCTETS_MAX)
    if decompresses > DECOMPRESSES_MAX:
        rapport.bloquer("zip_trop_lourd_decompresse", octets=decompresses, maximum=DECOMPRESSES_MAX)
    return donnees
