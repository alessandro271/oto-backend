"""Retire les fichiers de projet dont l'échéance est passée — boucle de fond dédiée.

Un gros fichier déposé par parties (`large_uploads`) est rangé avec une échéance
(`project_files.expires_at`, 14 jours par défaut, `large_uploads.keep_days`). Cette
boucle la fait tenir : l'objet du stockage d'ABORD, toutes versions comprises, la ligne
ENSUITE — une panne entre les deux laisse une ligne échue que le tour suivant reprend,
jamais un objet de plusieurs Go que plus rien ne désigne. Le journal du projet le dit (`project.file_expired`).

Le même tour abandonne les dépôts par parties que plus aucun lien ne peut clore
(`large_uploads.abandonner_depots_echus`) : aucune partie orpheline ne dépend d'une règle
posée à la main sur le seau.

N'écrit qu'en base et au stockage de l'instance : deux processus sur la même base
retirent au pire deux fois le même objet (`tiers=False`). Les versions sont retirées
une à une (`media_store.supprimer_toutes_versions`) : le versionnement du seau ne garde
pas un fichier dit « supprimé automatiquement ».

Hors de la boucle d'événements : le tour est SYNC, passé par `run_in_threadpool`.
"""
from __future__ import annotations

import asyncio
import logging

from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

_POLL_S = 3600
_LOT = 50


def purger(lot: int = _LOT) -> int:
    """Retire un lot de fichiers échus ; rend combien ont été retirés. L'objet part avec
    TOUTES ses versions (un seau versionné garderait sinon le contenu) ; si le stockage
    refuse, la ligne reste, et le tour suivant reprend ce fichier."""
    from . import db, media_store
    retires = 0
    for f in db.project_files_expired(lot):
        try:
            media_store.supprimer_toutes_versions(f["s3_key"])
        except media_store.MediaError as e:
            logger.warning("fichiers_echus: objet du fichier %s non retiré : %s", f["id"], e)
            continue
        if db.delete_project_file(int(f["id"])):
            db.log_project_activity(int(f["project_id"]), None, "project.file_expired",
                                    f.get("title") or f.get("filename"))
        retires += 1
    return retires


async def run_fichiers_echus_loop(interval: int = _POLL_S) -> None:
    logger.info("fichiers_echus: démarré (poll %ss).", interval)
    while True:
        try:
            if await run_in_threadpool(purger, _LOT) >= _LOT:
                continue
            from . import large_uploads
            await run_in_threadpool(large_uploads.abandonner_depots_echus)
        except Exception as e:  # noqa: BLE001 — un tour raté ne tue pas la boucle
            logger.warning("fichiers_echus: tour en échec : %s", e)
        await asyncio.sleep(interval)
