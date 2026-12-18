"""`oto-mcp runner secret` — le secret de machine du runner d'une instance, posé par la
mise en ligne, sans geste humain (#2269, étape 1).

Toute exécution de fond pour les clients passe par le runner (`oto-runner`). Sur une
instance montée par la chaîne de `deploy/cible/`, la montée d'un rôle installe le runner
et lui remet sa clé : ce module est la moitié « clé » de ce geste. Il est joué par le
déploiement, sous le lanceur du rôle (donc sur SA base), après la bascule :

    oto-mcp runner secret --fichier /etc/<i>/<r>/runner.env --label "<i>-<r> recette"

IDEMPOTENT : le secret brut n'existe que dans le fichier de l'unité (la base n'en garde
que le haché, `db/runner_workers.py`). Donc :
  - le fichier porte un secret que la base reconnaît (worker non révoqué) → rien ne
    change, le secret est GARDÉ ;
  - sinon (fichier absent, illisible, secret inconnu ou révoqué) → un worker est déclaré,
    son secret écrit dans le fichier (0600, écriture atomique), PUIS les autres workers
    actifs du même `label` sont révoqués : leur secret est perdu avec le fichier, ils ne
    serviraient plus qu'à un voleur.

Le secret ne passe JAMAIS dans les arguments, la sortie ni le journal : la commande ne
reçoit qu'un chemin, et ne dit que le `worker_sub` et ce qu'elle a fait. C'est pour cela
qu'elle écrit elle-même le fichier plutôt que d'imprimer un secret qu'un script
redirigerait : la sortie d'une montée remonte jusqu'au journal du workflow.

Le fichier est un `EnvironmentFile` systemd d'une seule ligne, `OTO_WORKER_SECRET=otow_…`
(le secret est en `token_urlsafe` : aucune citation nécessaire).

Codes de sortie : 0 secret gardé ou créé ; 1 refus (la cause est nommée sur stderr).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

VARIABLE = "OTO_WORKER_SECRET"

GARDE = "garde"
CREE = "cree"


class Refus(Exception):
    """La commande refuse ; le message nomme la cause."""


def lire_secret(fichier: Path) -> Optional[str]:
    """Le secret que porte le fichier, ou None s'il est absent ou n'en porte pas.

    Une ligne `OTO_WORKER_SECRET=…` exactement ; tout autre contenu vaut « pas de
    secret » et sera remplacé — le fichier appartient à ce geste seul."""
    try:
        texte = fichier.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    for ligne in texte.splitlines():
        cle, egal, valeur = ligne.partition("=")
        if egal and cle.strip() == VARIABLE:
            return valeur.strip() or None
    return None


def ecrire_secret(fichier: Path, secret: str) -> None:
    """Écrit le fichier d'environnement de l'unité, 0600 dès sa création, atomiquement :
    l'unité ne lit jamais un fichier à moitié écrit, et le secret n'existe à aucun
    instant sous des droits plus larges."""
    if not fichier.parent.is_dir():
        raise Refus(f"{fichier.parent} absent — l'amorce du rôle n'a pas tourné")
    tmp = fichier.with_name(fichier.name + ".nouveau")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{VARIABLE}={secret}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, fichier)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def assurer(fichier: Path, label: str) -> tuple[str, str]:
    """Garde le secret du fichier s'il est reconnu, sinon en crée un. → (`garde`|`cree`,
    worker_sub). Voir l'en-tête du module."""
    from .db import runner_workers as db

    label = (label or "").strip()
    if not label:
        raise Refus("--label vide : c'est le seul nom lisible du worker")
    actuel = lire_secret(fichier)
    if actuel:
        reconnu = db.verify_worker_secret(actuel)
        if reconnu is not None:
            return GARDE, reconnu["worker_sub"]
    cree = db.create_platform_worker(label)
    try:
        ecrire_secret(fichier, cree["secret"])
    except BaseException:
        # Un worker dont personne ne tient le secret : révoqué tout de suite, pour qu'il
        # ne reste pas une ligne active orpheline à chaque montée ratée.
        db.revoke_platform_worker(cree["worker_sub"])
        raise
    for w in db.list_platform_workers():
        if (w.get("label") == label and w["worker_sub"] != cree["worker_sub"]
                and w.get("revoked_at") is None and w.get("declared")):
            db.revoke_platform_worker(w["worker_sub"])
    return CREE, cree["worker_sub"]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="oto-mcp runner",
        description=("Le runner de l'instance (#2269). `secret` : garde ou crée le secret "
                     "de machine du worker et l'écrit dans le fichier d'environnement de "
                     "son unité — jamais sur la sortie."))
    sous = p.add_subparsers(dest="geste", required=True)
    s = sous.add_parser("secret", help="garde ou crée le secret de machine du worker")
    s.add_argument("--fichier", required=True, type=Path,
                   help="le fichier d'environnement de l'unité (OTO_WORKER_SECRET=…)")
    s.add_argument("--label", required=True, help="le nom lisible du worker")
    args = p.parse_args(argv)
    try:
        fait, sub = assurer(args.fichier, args.label)
    except Refus as refus:
        print(f"runner secret : REFUS — {refus}", file=sys.stderr)
        return 1
    if fait == GARDE:
        print(f"runner secret : worker {sub} gardé ({args.fichier} reconnu par la base)")
    else:
        print(f"runner secret : worker {sub} déclaré, secret écrit dans {args.fichier} "
              "(les précédents du même label sont révoqués)")
    return 0
