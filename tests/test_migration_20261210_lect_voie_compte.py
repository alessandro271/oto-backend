"""La révision `20261210_1900_lect_voie_compte` pose `lectures_sensibles.voie` et
`lectures_sensibles.compte`.

Deux colonnes NEUVES, nullables sans défaut, que le démarrage pose aussi (même DDL) : la
révision doit les poser sur une base d'AVANT (qui ne les a pas), ne rien faire sur une
base que le démarrage a déjà servie, et les retirer au retour arrière — sous le
déclencheur d'ajout seul, qui reste en place. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261210_1800_valeurs_a_remplir"
_REVISION = "20261210_1900_lect_voie_compte"
_COLONNES = ("compte", "voie")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name = 'lectures_sensibles' "
            "AND column_name = ANY(%s) ORDER BY column_name", (list(_COLONNES),)).fetchall()


def _declencheur(dsn) -> bool:
    import psycopg
    from oto_mcp.db.lectures_sensibles import NOM_DECLENCHEUR_AJOUT_SEUL
    with psycopg.connect(dsn) as c:
        return c.execute(
            "SELECT 1 FROM pg_trigger WHERE tgrelid = 'lectures_sensibles'::regclass "
            "AND tgname = %s", (NOM_DECLENCHEUR_AJOUT_SEUL,)).fetchone() is not None


_POSEES = [(c, "text", "YES", None) for c in _COLONNES]
_ABSENTES: list = []


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : colonnes retirées, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        for col in _COLONNES:
            c.execute(f"ALTER TABLE lectures_sensibles DROP COLUMN {col}")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_les_colonnes_et_le_retour_arriere_les_retire(base_d_avant):
    from alembic import command

    assert _etat(base_d_avant) == _ABSENTES
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEES
    assert _declencheur(base_d_avant)
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _ABSENTES
    assert _declencheur(base_d_avant)
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEES


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser les colonnes avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # les colonnes sont là : IF NOT EXISTS
    assert _etat(base_d_avant) == _POSEES
