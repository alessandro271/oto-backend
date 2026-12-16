"""Apify runs launched on the platform key — table `apify_runs`
(DDL: `schema/usage.py::APIFY_RUNS`).

A run outlives the call that started it, and only a read of the FINISHED run traces its
cost. This table records the run at launch, so that a read from another org bills
nobody (`tools/apify._hors_du_lanceur`), and the launcher's read closes the record.

NOT flattened into `db.__init__` (`noter`, `lire` and `marquer` are too common for that
surface) — callers write `db.apify_runs.<fn>`.

⚠️ Synchronous (psycopg): an async caller goes through `run_in_threadpool`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect

def noter(apify_run_id: str, *, org_id: Optional[int], sub: Optional[str], outil: str,
          actor_id: str, run_id: Optional[str], plafond_usd: Optional[float]) -> None:
    """The run was started. A second write of the same run keeps the first."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO apify_runs (apify_run_id, org_id, sub, outil, actor_id, run_id, "
            "plafond_usd) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (apify_run_id) DO NOTHING",
            (apify_run_id, org_id, sub, outil, actor_id, run_id, plafond_usd))


def lire(apify_run_id: str) -> Optional[dict]:
    """The recorded run, or None for a run launched outside this table."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM apify_runs WHERE apify_run_id = %s",
                           (apify_run_id,)).fetchone()
    return dict(row) if row else None


def marquer(apify_run_id: str, *, statut: str, cout_usd: Optional[float]) -> None:
    """The run's final state. The first figure stays: the biller keeps it too."""
    with _connect() as conn:
        conn.execute(
            "UPDATE apify_runs SET releve_le = NOW(), statut = %s, cout_usd = %s "
            "WHERE apify_run_id = %s AND releve_le IS NULL",
            (statut, cout_usd, apify_run_id))
