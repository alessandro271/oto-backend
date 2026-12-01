"""Les demandes d'effacement (`org_erasures`) : leur cycle, et rien d'autre.

    scheduled ──échéance──▶ running ──▶ done
        │                      │
        └─ annulée ─▶ cancelled └─ trop d'échecs ─▶ failed

- `scheduled` : le back de l'exploitant a commandé l'effacement (`service.org.erasure`,
  après avoir résilié) ; l'org est suspendue et la purge est fixée à `scheduled_for`
  (demande + `DELAI_DE_GRACE`). Encore annulable.
- `running` : la purge a commencé — plus d'annulation. Un passage qui échoue garde
  l'état et note `last_error` ; le suivant reprend. Au-delà de `ESSAIS_MAX`, `failed`
  appelle un opérateur.
- `done` : le reçu est écrit ; ce qui était personnel dans la demande est retiré.

Les états `requested` et `expired`, et les colonnes du lien de confirmation
(`token_hash`, `token_expires_at`, `confirm_sub`, `confirm_email`), sont ceux du parcours
par lien, retiré : le schéma les garde jusqu'à la révision qui les retirera, aucun code
ne les écrit plus. Une demande posée avant ce retrait les porte encore : `expirer` clôt
une demande `requested` restée en base, `annuler` et `terminer` vident ce qu'elles
portent de personnel (`_PERSONNEL`).
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from psycopg.types.json import Jsonb

from ..db import _connect

DELAI_DE_GRACE = timedelta(days=7)       # décision du 12/11/2026
ESSAIS_MAX = 5
VIVANTES = ("scheduled", "running")

_COLONNES_PUBLIQUES = (
    "id, org_id, state, via, reason, requested_by, requested_at, scheduled_for, "
    "cancelled_by, cancelled_at, started_at, finished_at, attempts, last_error, plan, "
    "receipt, commerce_erased_at")


# Ce qu'une demande porte de personnel, vidé à sa clôture : le périmètre figé (des
# comptes), et ce que l'ancien parcours par lien y écrivait.
_PERSONNEL = ("snapshot = NULL, org_name = NULL, confirm_sub = NULL, confirm_email = NULL, "
              "token_hash = NULL")


class DemandeEnConflit(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def vivante(org_id: int) -> Optional[dict]:
    with _connect() as conn:
        r = conn.execute(f"SELECT {_COLONNES_PUBLIQUES} FROM org_erasures "
                         "WHERE org_id = %s AND state = ANY(%s)", (org_id, list(VIVANTES))).fetchone()
    return dict(r) if r else None


def derniere(org_id: int) -> Optional[dict]:
    with _connect() as conn:
        r = conn.execute(f"SELECT {_COLONNES_PUBLIQUES} FROM org_erasures WHERE org_id = %s "
                         "ORDER BY id DESC LIMIT 1", (org_id,)).fetchone()
    return dict(r) if r else None


def lire(id_: int) -> Optional[dict]:
    with _connect() as conn:
        r = conn.execute(f"SELECT {_COLONNES_PUBLIQUES}, snapshot FROM org_erasures WHERE id = %s",
                         (id_,)).fetchone()
    return dict(r) if r else None


def programmer(*, org_id: int, reason: Optional[str], requested_by: str, snapshot: dict,
               plan: dict) -> dict:
    """Pose la demande `scheduled`, purge à `DELAI_DE_GRACE`. Lève `DemandeEnConflit`
    si une demande vit déjà (index unique `idx_org_erasures_vivante`)."""
    import psycopg
    try:
        with _connect() as conn:
            r = conn.execute(
                "INSERT INTO org_erasures (org_id, state, via, reason, requested_by, "
                "  scheduled_for, snapshot, plan) "
                "VALUES (%s, 'scheduled', 'operator', %s, %s, NOW() + %s, %s, %s) "
                f"RETURNING {_COLONNES_PUBLIQUES}",
                (org_id, reason, requested_by, DELAI_DE_GRACE, Jsonb(snapshot),
                 Jsonb(plan))).fetchone()
    except psycopg.errors.UniqueViolation as e:
        raise DemandeEnConflit("erasure_pending",
                               "Une demande d'effacement est déjà en cours pour cette org.") from e
    return dict(r)


def annuler(id_: int, *, by: str) -> Optional[dict]:
    """`scheduled` → `cancelled`. Ce qui était personnel est retiré."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE org_erasures SET state = 'cancelled', cancelled_by = %s, "
            f"  cancelled_at = NOW(), {_PERSONNEL} "
            "WHERE id = %s AND state = 'scheduled' "
            f"RETURNING {_COLONNES_PUBLIQUES}", (by, id_)).fetchone()
    return dict(r) if r else None


def expirer() -> int:
    """Clôt les demandes `requested` laissées par l'ancien parcours par lien : leur lien
    ne se confirme plus, et l'index « une demande vivante par org » les compte encore."""
    with _connect() as conn:
        return conn.execute(
            f"UPDATE org_erasures SET state = 'expired', {_PERSONNEL} "
            "WHERE state = 'requested' AND token_expires_at <= NOW()").rowcount


def dues() -> list[dict]:
    """Les demandes à faire avancer : échues, ou en cours (reprise)."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_COLONNES_PUBLIQUES}, snapshot FROM org_erasures "
            "WHERE (state = 'scheduled' AND scheduled_for <= NOW()) OR state = 'running' "
            "ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def demarrer(id_: int) -> bool:
    with _connect() as conn:
        return conn.execute(
            "UPDATE org_erasures SET state = 'running', "
            "  started_at = COALESCE(started_at, NOW()) "
            "WHERE id = %s AND (state = 'running' OR (state = 'scheduled' "
            "  AND scheduled_for <= NOW()))", (id_,)).rowcount == 1


def noter(id_: int, recu: dict) -> None:
    """Fusionne `recu` dans le reçu (étapes faites, comptes)."""
    with _connect() as conn:
        conn.execute("UPDATE org_erasures SET receipt = COALESCE(receipt, '{}'::jsonb) || %s "
                     "WHERE id = %s", (Jsonb(recu), id_))


def maj_snapshot(id_: int, snapshot: dict) -> None:
    with _connect() as conn:
        conn.execute("UPDATE org_erasures SET snapshot = %s WHERE id = %s AND state = 'running'",
                     (Jsonb(snapshot), id_))


def echec(id_: int, erreur: str) -> str:
    """Note l'échec d'un passage ; rend l'état (`running`, ou `failed` au-delà de
    `ESSAIS_MAX`)."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE org_erasures SET last_error = %s, attempts = attempts + 1, "
            "  state = CASE WHEN attempts + 1 >= %s THEN 'failed' ELSE state END "
            "WHERE id = %s RETURNING state", (erreur[:2000], ESSAIS_MAX, id_)).fetchone()
    return r["state"] if r else "unknown"


def terminer(id_: int, recu: dict) -> None:
    """`running` → `done`. Ce qui était personnel est retiré de la demande : seuls des
    nombres restent, dans le plan et le reçu."""
    with _connect() as conn:
        conn.execute(
            "UPDATE org_erasures SET state = 'done', finished_at = NOW(), last_error = NULL, "
            f"  receipt = COALESCE(receipt, '{{}}'::jsonb) || %s, {_PERSONNEL} "
            "WHERE id = %s AND state = 'running'", (Jsonb(recu), id_))


def commerce_a_efface(id_: int) -> bool:
    with _connect() as conn:
        return conn.execute(
            "UPDATE org_erasures SET commerce_erased_at = COALESCE(commerce_erased_at, NOW()) "
            "WHERE id = %s AND state = 'done'", (id_,)).rowcount == 1


def pour_le_commerce(limite: int = 100) -> list[dict]:
    """Ce que le commerce suit, tant qu'il ne l'a pas acquitté. Il a résilié AVANT de
    commander l'effacement : `scheduled` → rien à faire, encore annulable ; `running` →
    rien à faire, la purge a commencé ; `done` → il efface sa part, puis acquitte
    (`commerce_a_efface`)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, org_id, state, scheduled_for, finished_at FROM org_erasures "
            "WHERE state IN ('scheduled', 'running', 'done') AND commerce_erased_at IS NULL "
            "ORDER BY id LIMIT %s", (limite,)).fetchall()
    return [dict(r) for r in rows]
