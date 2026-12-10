"""La révision `20261210_0823_valeurs_a_remplir` : l'index des lignes vides de la recherche
`values`, première des deux étiquettes du retrait des GIN d'expression. Additive : elle
pose l'index, ne retire rien, et la lecture ne change pas (`pretes` reste sur les deux
GIN des colonnes). Jouée sur une vraie base.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent.parent
_PRECEDENTE = "20261209_0948_app_edited_by"
_REVISION = "20261210_0823_valeurs_a_remplir"
_GARDES = ("idx_datastore_rows_valeurs_fts", "idx_datastore_rows_valeurs_trgm")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _present(nom: str) -> bool:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        ligne = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (nom,)).fetchone()
    return bool(ligne["ok"])


@pytest.fixture
def base_d_avant(live, pg_module_dsn):
    """La base servie d'avant : les deux GIN d'expression, sans l'index des lignes
    vides, estampillée à la révision précédente. Reposée avant chaque test."""
    import psycopg
    from alembic import command

    from oto_mcp.db import valeurs_servies as vs

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute(f"DROP INDEX IF EXISTS {vs.INDEX_A_REMPLIR.nom}")
    command.stamp(_alembic(), _PRECEDENTE)
    vs.oublier()
    yield pg_module_dsn
    vs.oublier()


def test_la_revision_pose_l_index_sans_rien_retirer(base_d_avant):
    from alembic import command

    from oto_mcp.db import valeurs_servies as vs

    assert all(_present(n) for n in _GARDES)
    pretes_avant = vs.pretes()
    command.upgrade(_alembic(), _REVISION)
    assert _present(vs.INDEX_A_REMPLIR.nom)
    assert all(_present(n) for n in _GARDES), "rien n'est retiré à cette étiquette"
    vs.oublier()
    assert vs.pretes() is pretes_avant, "la lecture ne change pas à cette étiquette"
    command.upgrade(_alembic(), _REVISION)        # rejouée : rien à faire, rien ne lève


def test_table_trop_grosse_le_geste_est_manuel(base_d_avant, monkeypatch):
    from alembic import command

    from oto_mcp.db import index_concurrent as ic, valeurs_servies as vs

    # Seuil négatif : la table compte toujours « trop » de lignes, base vide comprise.
    monkeypatch.setattr(vs, "INDEX_A_REMPLIR", replace(vs.INDEX_A_REMPLIR, max_lignes=-1))
    with pytest.raises(ic.ConstructionManuelleRequise):
        command.upgrade(_alembic(), _REVISION)
    assert not _present(vs.INDEX_A_REMPLIR.nom)


def test_le_retour_arriere_retire_l_index(base_d_avant):
    from alembic import command

    from oto_mcp.db import valeurs_servies as vs

    command.upgrade(_alembic(), _REVISION)
    command.downgrade(_alembic(), _PRECEDENTE)
    assert not _present(vs.INDEX_A_REMPLIR.nom)
    assert all(_present(n) for n in _GARDES)
