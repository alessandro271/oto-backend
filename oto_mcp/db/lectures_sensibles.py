"""Le journal des lectures sensibles (`lectures_sensibles`) et sa conservation par org.

**Ajout seul.** Ce module est le seul écrivain de la table, et il n'y fait que deux
gestes : `ecrire` (INSERT) et `purger` (DELETE au-delà de la durée fixée par l'org, la
seule exception). Aucun UPDATE, aucun autre DELETE : `tests/test_lectures_sensibles.py`
(`test_ajout_seul`) lit toutes les requêtes du dépôt qui nomment la table et refuse le reste.

**Écrit sur SA connexion, validé avant de rendre.** `ecrire` emprunte une connexion au
pool et valide sa transaction avant de rendre la main, quelle que soit la portée de
l'appelant : une `transaction_d_ecriture()` englobante validerait plus tard (ou jamais),
et la lecture serait rendue sans ligne écrite ; une portée `reuse_connection()` est en
lecture seule. Les lignes d'un même appel partent dans UNE transaction.

**Le curseur sans perte** (`page`) : voir `docs/lectures-sensibles.md` §Curseur. Une
ligne n'est servie que si la transaction qui l'a écrite est sous l'horizon
`pg_snapshot_xmin(pg_current_snapshot())`, et l'ordre est `(xact_id, id)` — jamais
l'`id` seul : deux transactions concurrentes valident dans le désordre de leurs `id`.
"""
from __future__ import annotations

from typing import Optional

from . import _hors_boucle
from ._conn import _connect, _get_pool

TABLE = "lectures_sensibles"
TABLE_CONSERVATION = "lectures_sensibles_conservation"
#: La colonne du curseur : l'identifiant de la transaction d'écriture (`xid8`).
COLONNE_XACT = "xact_id"

#: Les colonnes servies par la route de service — jamais `org_id` (la route le porte),
#: ni `xact_id` (il vit dans le curseur, opaque).
COLONNES_SERVIES = ("id", "lu_le", "utilisateur_id", "courriel", "token_kind", "outil",
                    "connecteur", "nature", "dossier", "patient", "call_uid")

_INSERT = ("INSERT INTO lectures_sensibles (org_id, utilisateur_id, courriel, token_kind, "
           "outil, connecteur, nature, dossier, patient, call_uid) "
           "VALUES (%(org_id)s, %(utilisateur_id)s, %(courriel)s, %(token_kind)s, "
           "%(outil)s, %(connecteur)s, %(nature)s, %(dossier)s, %(patient)s, %(call_uid)s)")

#: L'écriture se fait sur le chemin d'un appel d'outil : bornée, jamais une attente.
_DELAI_ECRITURE_MS = 5000


def ecrire(lignes: list[dict]) -> int:
    """Écrit les lignes d'UN appel dans une seule transaction, VALIDÉE au retour. Lève
    sur tout échec (rien n'est écrit) : c'est à l'appelant de refuser la lecture."""
    if not lignes:
        return 0
    _hors_boucle.verifier()
    with _get_pool().connection() as conn:
        with conn.transaction():
            conn.execute(f"SET LOCAL statement_timeout = {_DELAI_ECRITURE_MS}")
            with conn.cursor() as cur:
                cur.executemany(_INSERT, lignes)
    return len(lignes)


def page(org_id: int, *, apres: Optional[tuple[str, int]], limite: int,
         connecteur: Optional[str] = None) -> list[dict]:
    """Les lignes de `org_id` après le curseur `(xact_id, id)`, dans l'ordre
    `(xact_id, id)`, limitées à celles dont la transaction d'écriture est sous l'horizon
    (toutes les transactions plus anciennes sont closes : aucune ligne ne naîtra plus
    avant elles). Une ligne importée d'une autre instance (`xact_id` NULL, colonne
    dérivée de l'export de périmètre) vaut l'origine : servie d'emblée.

    Chaque ligne rend aussi `xact_id` (texte) : de quoi poser le curseur suivant."""
    x, i = apres if apres is not None else ("0", 0)
    filtre = "AND connecteur = %(connecteur)s " if connecteur else ""
    with _connect() as conn:
        return conn.execute(
            "SELECT id, to_char(lu_le AT TIME ZONE 'UTC', "
            "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') AS lu_le, utilisateur_id, courriel, "
            "token_kind, outil, connecteur, nature, dossier, patient, call_uid, "
            "COALESCE(xact_id, '0'::xid8)::text AS xact_id "
            "FROM lectures_sensibles "
            "WHERE org_id = %(org)s "
            "AND (COALESCE(xact_id, '0'::xid8), id) > (%(x)s::xid8, %(i)s) "
            "AND COALESCE(xact_id, '0'::xid8) < pg_snapshot_xmin(pg_current_snapshot()) "
            + filtre +
            "ORDER BY COALESCE(xact_id, '0'::xid8), id LIMIT %(n)s",
            {"org": org_id, "x": str(x), "i": int(i), "n": int(limite),
             "connecteur": connecteur}).fetchall()


# ── conservation : la durée fixée par l'org ────────────────────────────────────

def conservation(org_id: int) -> Optional[dict]:
    """`{jours, pose_le, pose_par}` posé par l'org, ou None (rien n'est purgé)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT jours, pose_le, pose_par FROM lectures_sensibles_conservation "
            "WHERE org_id = %s", (org_id,)).fetchone()


def poser_conservation(org_id: int, jours: int, pose_par: str) -> dict:
    with _connect() as conn:
        return conn.execute(
            "INSERT INTO lectures_sensibles_conservation (org_id, jours, pose_par) "
            "VALUES (%s, %s, %s) ON CONFLICT (org_id) DO UPDATE SET "
            "jours = EXCLUDED.jours, pose_le = now(), pose_par = EXCLUDED.pose_par "
            "RETURNING jours, pose_le, pose_par", (org_id, jours, pose_par)).fetchone()


_ECHUE = ("l.org_id = c.org_id AND l.lu_le < now() - make_interval(days => c.jours)")


def compter_purgeables() -> int:
    with _connect() as conn:
        return int(conn.execute(
            "SELECT count(*) AS n FROM lectures_sensibles l "
            f"JOIN lectures_sensibles_conservation c ON {_ECHUE}").fetchone()["n"])


def purger() -> int:
    """La SEULE suppression du journal : les lignes plus anciennes que la durée fixée
    par leur org. Une org qui n'a rien fixé ne perd rien."""
    with _connect() as conn:
        return conn.execute(
            "DELETE FROM lectures_sensibles l USING lectures_sensibles_conservation c "
            f"WHERE {_ECHUE}").rowcount
