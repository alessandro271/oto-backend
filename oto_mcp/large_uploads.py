"""Gros fichiers de projet (vidéos de plusieurs Go) : dépôt multipart DIRECT au stockage.

Le lien d'upload signé (`upload_tokens`, #105) lit le corps dans le backend, borné à
25 Mo : au-delà, un fichier passerait des minutes dans un handler, et tiendrait la
mémoire d'un serveur mono-boucle. Ici, les octets ne passent JAMAIS par le backend :

1. **Ouverture** (`oto_upload_url target=project_file large=true`) : le backend ouvre un
   dépôt multipart sur une clé qu'il choisit (`project-files/<projet>/<aléa>/<nom>`) et
   SCELLE la clé et l'`UploadId` dans un jeton signé (`typ=upload_large`). Le client ne
   fournit ni l'une ni l'autre : il ne peut viser que ce dépôt-là.
   L'EXTENSION du nom rangé est jugée ici, avant d'ouvrir quoi que ce soit
   (`media_store.extension_de_gros_fichier` : la table des fichiers de projet, réduite
   aux médias — image, audio, vidéo, PDF) ; le type déclaré n'entre pas en compte. Le
   plafond de l'org aussi : dépôts ouverts, octets de gros fichiers non échus.
2. **Parties** (`GET …/part/<n>?size=<octets>`) : une URL PUT présignée par partie, à
   la demande, bornée en DURÉE (une heure) et en TAILLE (`Content-Length` signé :
   `PART_SIZE` au plus, et jamais au-delà du plafond compté depuis le début de la
   partie). Le client y envoie ces octets bruts, la dernière partie est plus courte.
   Rien ne se compte côté backend : le stockage tient l'état.
3. **Clôture** (`POST …/complete`) : le backend LISTE lui-même les parties reçues (le
   client ne renvoie aucun ETag), vérifie qu'elles se suivent depuis 1, que toutes sauf
   la dernière font `PART_SIZE`, que le total tient sous le plafond (le sien et celui de
   l'org), clôt, relit le
   début du fichier (le contrôle d'octets que la table lie à l'extension, CASA 5.2.1)
   et range la ligne `project_files`. Le jeton est CONSOMMÉ ici (usage unique), pas à
   la première partie. Après la consommation, tout échec RETIRE l'objet, toutes
   versions comprises : rien de clos ne reste sans ligne, ni dans l'historique du seau.
4. **Abandon** (`DELETE …`) : le dépôt est abandonné, ses parties libérées. Un dépôt
   jamais clos est abandonné par la boucle `fichiers_echus` dès que plus aucun lien ne
   peut le clore (`abandonner_depots_echus` : vie du jeton + une URL de partie + 1 h).

5. **Échéance** : un gros fichier est un TRANSIT (le montrer, le relayer vers YouTube ou
   une autre plateforme), pas une archive. Il est rangé avec une échéance
   (`project_files.expires_at`, `keep_days()` : 14 jours par défaut), dite à chaque
   surface — la réponse d'`oto_upload_url`, la page d'upload, l'accusé, les listes de
   fichiers. Passée, `fichiers_echus` retire l'objet (toutes ses versions) et la ligne.
   Un gros fichier ne s'ouvre jamais au web (`me.project_file.set_public` : 409).

À chaque étape, l'identité scellée repasse par la garde (`garde_identite`) et l'écriture
du projet est REJUGÉE (`upload_tokens.check_target_access`) : un jeton de 24 h ne survit
pas à un accès retiré.

Limites Scaleway : 1 000 parties, 5 Mo à 5 Go chacune. `PART_SIZE` fixe (100 Mio par
défaut) : la page d'upload d'un humain ne connaît la taille qu'une fois le fichier
choisi, donc la taille n'est pas déclarée à l'ouverture — le plafond se juge à la
clôture, et à chaque partie demandée (`n × PART_SIZE`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import secrets
from typing import Optional
from urllib.parse import quote

from . import media_store, upload_tokens

logger = logging.getLogger(__name__)

TYP = "upload_large"
#: Le plafond du dépôt scaleway en parties.
MAX_PARTS = 1000
_MIB = 1024 * 1024


def part_size() -> int:
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_PART_BYTES")
    taille = int(raw) if raw else 100 * _MIB
    # En Mio entiers : le découpage côté client (`dd bs=1M`) compte en Mio.
    return max(5, min(taille // _MIB, 5 * 1024)) * _MIB


def max_bytes() -> int:
    """Le plafond d'un gros fichier : 10 Gio par défaut — une heure de vidéo 1080p tient
    en 2 à 4 Go, une heure de 4K autour de 10 ; au-delà, c'est un usage d'archive, pas de
    transit. Jamais au-delà de ce que 1 000 parties de `part_size()` peuvent porter."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_MAX_BYTES")
    plafond = int(raw) if raw else 10 * 1024 * _MIB
    return min(plafond, MAX_PARTS * part_size())


def ttl() -> int:
    """Durée de vie du lien : 24 h par défaut (un fichier de 10 Go sur une ligne lente),
    jamais au-delà — la table d'usage unique oublie un jeton consommé après un jour."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_TTL_S")
    return max(600, min(int(raw) if raw else 86400, 86400))


def keep_days() -> int:
    """Combien de jours un gros fichier reste dans le projet après son dépôt : 14 par
    défaut. Passé ce délai, `fichiers_echus` le retire (objet et ligne) — un gros fichier
    est un TRANSIT (montrer, relayer vers une plateforme), pas une archive."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS")
    return max(1, min(int(raw) if raw else 14, 365))


def retention_notice(lang: str = "en") -> str:
    """La phrase dite à l'utilisateur partout où le gros fichier se dépose."""
    j = keep_days()
    if lang == "fr":
        return (f"Les gros fichiers sont gardés {j} jours après le dépôt, puis supprimés "
                "automatiquement. Télécharge-le ou envoie-le ailleurs avant.")
    return (f"Large files are kept for {j} days after the upload, then deleted "
            "automatically. Download it or send it on before then.")


#: Une URL de partie vit une heure : une partie de 100 Mio passe largement.
PART_URL_TTL = 3600
#: Le début relu à la clôture pour juger le type : 64 Kio (une signature, un en-tête).
_DEBUT_LU = 64 * 1024


# ── Le plafond d'une ORG ───────────────────────────────────────────────────────────
# Un gros fichier coûte au stockage et à la sortie : une org ne tient à la fois que
# `max_open_per_org()` dépôts ouverts et `max_active_bytes_per_org()` octets de gros
# fichiers non échus. Jugé à l'ouverture (dépôts ouverts, octets déjà actifs) et à la
# clôture (octets actifs + ce fichier). L'org est celle où VIT le projet
# (`apps_manifeste.org_du_projet`) ; un projet sans org est son propre périmètre.

def max_open_per_org() -> int:
    """Dépôts par parties ouverts à la fois par org : 3 par défaut — un humain dépose un
    fichier à la fois, un agent en relaie quelques-uns ; davantage, c'est une boucle."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN")
    return max(1, min(int(raw) if raw else 3, 100))


def max_active_bytes_per_org() -> int:
    """Octets de gros fichiers non échus par org : 20 Gio par défaut — deux fichiers au
    plafond, ou une dizaine de vidéos d'une heure, gardés `keep_days()` jours."""
    raw = os.environ.get("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES")
    return max(_MIB, int(raw) if raw else 20 * 1024 * _MIB)


def _org_du_projet(pid: int, connus: dict) -> Optional[int]:
    if pid not in connus:
        from .capabilities.apps_manifeste import org_du_projet
        connus[pid] = org_du_projet(pid)
    return connus[pid]


def _cle_de_verrou(org: Optional[int], pid: int) -> str:
    return f"org:{org}" if org is not None else f"project:{pid}"


def _juger_droit(org: Optional[int]) -> None:
    """Le droit déclaré `large_project_files` de l'org où vit le projet — FERMÉ par
    défaut, ouvert org par org (décision du 02/12/2026). Un projet sans org ne l'a
    jamais. Lève `UploadError(403, "large_files_not_enabled")`."""
    from . import access, entitlements_catalogue as catalogue
    if org is None or not access.org_has(org, catalogue.LARGE_PROJECT_FILES):
        raise upload_tokens.UploadError(
            403, "large_files_not_enabled",
            "Large uploads aren't enabled for this project's organization: send the file "
            "through the regular upload (25 MB), or ask the platform to enable them.")


def _depots_ouverts(org: int, connus: dict) -> int:
    """Les dépôts encore clôturables (ouverts depuis moins que la vie d'un jeton) des
    projets de cette org."""
    limite = datetime.now(timezone.utc) - timedelta(seconds=ttl())
    n = 0
    for d in media_store.depots_multipart("project-files/"):
        segment = d["key"].split("/")[1]
        if (d["initiated"] >= limite and segment.isdigit()
                and _org_du_projet(int(segment), connus) == org):
            n += 1
    return n


def _octets_actifs(org: int, connus: dict) -> int:
    from . import db
    return sum(int(f["size_bytes"] or 0) for f in db.project_files_large_active()
               if _org_du_projet(int(f["project_id"]), connus) == org)


def _juger_plafond_org(org: int, connus: dict, *, ajout: Optional[int]) -> None:
    """À l'ouverture (`ajout=None`) : moins de `max_open_per_org()` dépôts ouverts, et des
    octets actifs sous le plafond. À la clôture (`ajout` = la taille du fichier) : les
    octets actifs plus ce fichier sous le plafond. Lève `UploadError` nommé. Appelé SOUS
    le verrou de l'org (`db.verrou_gros_fichiers`), avec l'écriture qu'il autorise."""
    if ajout is None and _depots_ouverts(org, connus) >= max_open_per_org():
        raise upload_tokens.UploadError(
            429, "too_many_large_uploads",
            f"This organization already has {max_open_per_org()} large uploads open: "
            "complete or abort one (or let its link expire), then try again.")
    actifs, plafond = _octets_actifs(org, connus), max_active_bytes_per_org()
    if (actifs >= plafond) if ajout is None else (actifs + ajout > plafond):
        raise upload_tokens.UploadError(
            413, "large_files_quota_exceeded",
            f"This organization's large files already hold {actifs} bytes, ceiling "
            f"{plafond}: delete some (or wait until they expire), then try again"
            + ("." if ajout is None else " — the same link completes this upload."))


def ouvrir(sub: str, org_id: Optional[int], target: dict) -> tuple[str, int, dict]:
    """Ouvre le dépôt multipart d'un fichier de projet et rend `(jeton, exp, cible)`.
    Suppose l'autz déjà jugée (`check_target_access`). Le droit de l'org, le plafond et
    l'ouverture se décident SOUS le verrou de l'org : deux ouvertures simultanées ne
    passent pas toutes deux la dernière place."""
    from . import db
    pid = int(target["project_id"])
    filename = target.get("filename") or "file"
    connus: dict = {}
    org = _org_du_projet(pid, connus)
    with db.verrou_gros_fichiers(_cle_de_verrou(org, pid)):
        _juger_droit(org)
        # CASA 5.2.1 : l'extension du nom RANGÉ, hors des gros fichiers admis, 415
        # `file_type` AVANT d'ouvrir quoi que ce soit ; le début du fichier la confirme
        # à la clôture. Le type déclaré (`content_type`) n'entre pas dans la décision.
        ext = media_store.extension_de_gros_fichier(filename)
        mime = media_store.PROJECT_FILE_EXTENSIONS[ext].type
        _juger_plafond_org(org, connus, ajout=None)
        key = (f"project-files/{quote(str(pid), safe='')}/{secrets.token_hex(16)}/"
               f"{media_store.nom_sur(filename)}")
        upload_id = media_store.ouvrir_multipart(
            key, media_store.servi_fichier_projet(mime), filename)
    scelle = {**target, "kind": "project_file_large", "key": key, "upload_id": upload_id,
              "ext": ext, "served_type": mime, "part_size": part_size(),
              "max_bytes": max_bytes()}
    jeton, exp = upload_tokens.sign(sub, org_id, scelle, ttl=ttl(), typ=TYP)
    return jeton, exp, scelle


def verifier(jeton: str) -> Optional[dict]:
    return upload_tokens.verify(jeton, typ=TYP)


def juger(payload: dict) -> None:
    """Rejuge l'identité et l'écriture du projet — à CHAQUE étape. Lève `UploadError`."""
    from . import garde_identite
    sub, target = payload["sub"], payload["target"]
    if (coupe := garde_identite.refus(sub)):
        raise upload_tokens.UploadError(403, *coupe)
    upload_tokens.check_target_access(sub, {**target, "kind": "project_file"})


def url_de_partie(payload: dict, numero: int, taille: Optional[int]) -> str:
    """L'URL présignée de la partie `numero`, pour un corps d'EXACTEMENT `taille` octets
    (signée : le stockage refuse toute autre longueur). `taille` va de 1 à `part_size`,
    et la partie finit sous le plafond : la somme de ce qu'un jeton peut déposer est donc
    bornée par `max_bytes`, quoi que fasse le client."""
    target = payload["target"]
    taille_partie, plafond = int(target["part_size"]), int(target["max_bytes"])
    if not 1 <= numero <= MAX_PARTS:
        raise upload_tokens.UploadError(400, "bad_part_number",
                                        f"Part numbers go from 1 to {MAX_PARTS}.")
    if taille is None or not 1 <= taille <= taille_partie:
        raise upload_tokens.UploadError(
            400, "bad_part_size",
            f"`size` (the exact byte length of part {numero}) is required: from 1 to "
            f"{taille_partie} — every part but the last is exactly {taille_partie} bytes.")
    if (numero - 1) * taille_partie + taille > plafond:
        raise upload_tokens.UploadError(
            413, "content_too_large",
            f"Part {numero} would end beyond the {plafond} bytes ceiling.")
    juger(payload)
    try:
        return media_store.presign_partie(target["key"], target["upload_id"], numero,
                                          taille, expiry=PART_URL_TTL)
    except media_store.MediaError as e:
        raise upload_tokens.UploadError(e.status, e.code, str(e))


def _juger_parties(parties: list[dict], taille_partie: int, plafond: int) -> int:
    """Le total des parties reçues, ou un refus nommé : 1..n sans trou, toutes de
    `taille_partie` sauf la dernière, sous le plafond."""
    if not parties:
        raise upload_tokens.UploadError(400, "empty_body", "No part was received.")
    manquantes = sorted(set(range(1, parties[-1]["n"] + 1)) - {p["n"] for p in parties})
    if manquantes:
        raise upload_tokens.UploadError(
            400, "missing_parts", f"Parts missing: {manquantes[:20]} — send them, then "
                                  "complete again.")
    for p in parties[:-1]:
        if p["size"] != taille_partie:
            raise upload_tokens.UploadError(
                400, "bad_part_size",
                f"Part {p['n']} is {p['size']} bytes: every part but the last is exactly "
                f"{taille_partie} bytes. Send it again, then complete.")
    total = sum(p["size"] for p in parties)
    if total > plafond:
        raise upload_tokens.UploadError(413, "content_too_large",
                                        f"{total} bytes, ceiling {plafond}.")
    return total


def terminer(payload: dict) -> dict:
    """Clôt le dépôt et range le fichier dans le projet. Rend l'accusé LÉGER du lien
    signé (oto#86) : le nom et la taille, jamais un identifiant interne. Le droit de
    l'org, son plafond et la ligne qu'ils autorisent se décident SOUS le verrou de l'org."""
    from . import db
    juger(payload)
    pid = int(payload["target"]["project_id"])
    connus: dict = {}
    org = _org_du_projet(pid, connus)
    with db.verrou_gros_fichiers(_cle_de_verrou(org, pid)):
        return _terminer(payload, org, connus)


def _terminer(payload: dict, org: Optional[int], connus: dict) -> dict:
    from . import db, redaction
    sub, target = payload["sub"], payload["target"]
    key, upload_id = target["key"], target["upload_id"]
    try:
        _juger_droit(org)
    except upload_tokens.UploadError:
        # Le droit a été retiré pendant le dépôt : le dépôt s'arrête là — jeton
        # consommé, parties libérées, objet déjà clos retiré.
        if db.consume_upload_token(payload["jti"]):
            media_store.abandonner_multipart(key, upload_id)
            _retirer(key)
        raise
    nb_parties = None
    try:
        parties = media_store.parties_recues(key, upload_id)
    except media_store.MediaError as e:
        if e.code != "upload_not_found":
            raise upload_tokens.UploadError(e.status, e.code, str(e))
        # Le dépôt n'existe plus : déjà clos (une clôture précédente a échoué APRÈS la
        # fermeture — reprise ici), ou abandonné (rien à ranger). L'objet le dit.
        try:
            total = media_store.taille_objet(key)
        except media_store.MediaError:
            raise upload_tokens.UploadError(409, "token_already_used") from None
    else:
        total = _juger_parties(parties, int(target["part_size"]), int(target["max_bytes"]))
        nb_parties = len(parties)
        # Le plafond de l'org, avec ce fichier : refusé sans fermer ni consommer — le
        # même lien clôt quand de la place s'est libérée.
        _juger_plafond_org(org, connus, ajout=total)
        # FERMER d'abord, consommer ensuite : une panne passagère entre les deux laisse
        # un objet clos que la clôture suivante range (branche ci-dessus) — l'inverse
        # laissait un dépôt de 50 Go que plus aucun lien ne pouvait clore.
        try:
            media_store.clore_multipart(key, upload_id, parties)
        except media_store.MediaError as e:
            raise upload_tokens.UploadError(e.status, e.code, str(e))
    # Usage unique : deux clôtures concurrentes ne rangent qu'une ligne.
    if not db.consume_upload_token(payload["jti"]):
        raise upload_tokens.UploadError(409, "token_already_used")
    # Le jeton est consommé : plus aucun lien ne rangera cet objet. Tout échec d'ici à
    # la ligne le RETIRE — un objet de plusieurs Go ne reste jamais clos sans ligne.
    pid = int(target["project_id"])
    filename = target.get("filename") or "file"
    echeance = datetime.now(timezone.utc) + timedelta(days=keep_days())
    try:
        servi = _juger_le_debut(target)
        row = db.add_project_file(pid, key, filename, mime=servi, size_bytes=total,
                                  title=target.get("title"),
                                  description=target.get("description"), created_by=sub,
                                  expires_at=echeance)
    except Exception:
        _retirer(key)
        raise
    db.log_project_activity(pid, sub, "project.file_add", target.get("title") or filename)
    return {"ok": True, "kind": "project_file",
            **redaction.champs_autorises(row, "filename"), "bytes": total,
            "expires_at": echeance.replace(microsecond=0).isoformat(),
            "notice": retention_notice(),
            **({"parts": nb_parties} if nb_parties is not None else {})}


def _retirer(key: str) -> None:
    """Retire un objet clos qui ne sera jamais rangé, TOUTES versions comprises (la
    version que la clôture vient de créer d'abord) : un contenu refusé ne reste pas dans
    l'historique du seau. Un échec du stockage est journalisé, et la réponse reste le
    refus d'origine."""
    try:
        media_store.supprimer_toutes_versions(key)
    except media_store.MediaError as e:
        logger.warning("large_uploads: objet refusé non retiré (%s) : %s", key, e)


def _juger_le_debut(target: dict) -> str:
    """CASA 5.2.1 : le début du fichier clos passe le contrôle d'octets que la table lie
    à son extension (une signature de format) — sinon 415 `file_type`.
    Rend le type rangé."""
    ext = target["ext"]
    try:
        debut = media_store.lire_debut(target["key"], _DEBUT_LU)
    except media_store.MediaError as e:
        raise upload_tokens.UploadError(e.status, e.code, str(e))
    if not media_store.debut_atteste(ext, debut):
        raise upload_tokens.UploadError(
            415, "file_type",
            f"The content of this file isn't a {ext} file (judged on its bytes): it was "
            "removed. Name it after what it is.")
    return target["served_type"]


def abandonner(payload: dict) -> dict:
    target = payload["target"]
    juger(payload)
    from . import db
    if not db.consume_upload_token(payload["jti"]):
        raise upload_tokens.UploadError(409, "token_already_used")
    media_store.abandonner_multipart(target["key"], target["upload_id"])
    return {"ok": True, "kind": "project_file", "aborted": True}


def abandonner_depots_echus() -> int:
    """Abandonne les dépôts par parties que plus aucun lien ne peut clore : ouverts
    depuis plus que la vie d'un jeton, plus celle d'une URL de partie, plus une heure de
    marge. Joué par la boucle `fichiers_echus` ; rend combien."""
    return media_store.abandonner_depots_anciens("project-files/",
                                                 ttl() + PART_URL_TTL + 3600)


def libelle(target: dict, lang: str = "en") -> str:
    """Libellé de la page d'upload (servie sans authentification) : le nom seul."""
    gio = max_bytes() / (1024 * _MIB)
    j = keep_days()
    if lang == "fr":
        return (f"fichier « {target.get('filename')} » (jusqu’à {gio:.0f} Go, gardé "
                f"{j} jours)")
    return f"file “{target.get('filename')}” (up to {gio:.0f} GB, kept {j} days)"
