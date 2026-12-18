"""Apps en plusieurs fichiers : le STOCKAGE des arbres (`app_trees`) et des contenus
(`app_blobs`) — `docs/apps.md` § Une app en plusieurs fichiers.

Un contenu de fichier est adressé par son sha256 et stocké une fois par app ; un arbre
est la liste ordonnée `(chemin, empreinte)`, immuable, adressé par son empreinte. L'état
vivant, le brouillon et chaque révision NOMMENT un arbre (`tree_id`) au lieu d'en porter
une copie : une version qui ne change qu'un fichier ne coûte que ce fichier.

Toutes les fonctions qui écrivent prennent la connexion de l'appelant, qui tient le
verrou de la ligne de l'app (`FOR UPDATE`) : stocker un arbre, l'écrire sur l'app puis
ramasser ce que plus rien ne cite se fait dans UNE transaction, et deux écritures de la
même app ne se croisent pas.

NON aplati dans `db.*` : `db.app_arbres.<fn>`.
"""
from __future__ import annotations

import hashlib
from typing import Optional

from ._conn import _connect


def _sha(contenu: str) -> str:
    return hashlib.sha256(contenu.encode("utf-8")).hexdigest()


def empreinte(entrees: list[tuple[str, str]]) -> str:
    """L'empreinte d'un arbre — ses chemins dans l'ordre et l'empreinte de chaque contenu.
    La même que `capabilities/apps_arbre.empreinte_arbre` (le module pur ne lit pas la
    base, la base ne lit pas les capacités)."""
    h = hashlib.sha256()
    for chemin, blob in entrees:
        h.update(chemin.encode("utf-8") + b"\x00" + blob.encode("ascii") + b"\n")
    return h.hexdigest()


def stocker(conn, app_id: int, fichiers: list[tuple[str, str]]) -> int:
    """Pose les contenus neufs et l'arbre (s'il n'existe pas déjà) ; rend son id. Sous le
    verrou de l'app, dans la transaction de l'appelant."""
    shas = [_sha(c) for _, c in fichiers]
    neufs = {s: c for s, (_, c) in zip(shas, fichiers)}
    conn.execute(
        "INSERT INTO app_blobs (app_id, sha256, content, size) "
        "SELECT %s, x.sha, x.content, octet_length(x.content) "
        "FROM unnest(%s::text[], %s::text[]) AS x(sha, content) "
        "ON CONFLICT (app_id, sha256) DO NOTHING",
        (app_id, list(neufs), list(neufs.values())))
    chemins = [p for p, _ in fichiers]
    return int(conn.execute(
        "INSERT INTO app_trees (app_id, sha256, paths, blobs) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (app_id, sha256) DO UPDATE SET sha256 = EXCLUDED.sha256 RETURNING id",
        (app_id, empreinte(list(zip(chemins, shas))), chemins, shas)).fetchone()["id"])


def fichiers(tree_id: int, conn=None) -> Optional[list[tuple[str, str]]]:
    """L'arbre, ses contenus compris, dans l'ordre. `None` = arbre inconnu."""
    def lire(c):
        return c.execute(
            "SELECT x.path, b.content FROM app_trees t "
            "CROSS JOIN LATERAL unnest(t.paths, t.blobs) WITH ORDINALITY AS x(path, sha, n) "
            "JOIN app_blobs b ON b.app_id = t.app_id AND b.sha256 = x.sha "
            "WHERE t.id = %s ORDER BY x.n", (int(tree_id),)).fetchall()
    if conn is not None:
        rows = lire(conn)
    else:
        with _connect() as c:
            rows = lire(c)
    if not rows:
        return None
    return [(r["path"], r["content"]) for r in rows]


def ramasser(conn, app_id: int) -> None:
    """Retire les arbres de l'app que ni l'état vivant, ni le brouillon, ni une révision
    gardée ne citent, puis les contenus qu'aucun arbre restant ne cite. Dans la
    transaction de l'appelant, APRÈS son écriture (un arbre tout juste posé est déjà
    cité)."""
    conn.execute(
        "DELETE FROM app_trees t WHERE t.app_id = %s "
        "AND NOT EXISTS (SELECT 1 FROM apps a WHERE a.id = t.app_id "
        "                AND t.id IN (a.tree_id, a.draft_tree_id)) "
        "AND NOT EXISTS (SELECT 1 FROM app_revisions r WHERE r.app_id = t.app_id "
        "                AND r.tree_id = t.id)", (app_id,))
    conn.execute(
        "DELETE FROM app_blobs b WHERE b.app_id = %s AND NOT EXISTS ("
        "  SELECT 1 FROM app_trees t WHERE t.app_id = b.app_id AND b.sha256 = ANY(t.blobs))",
        (app_id,))
