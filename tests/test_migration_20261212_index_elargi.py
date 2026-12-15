"""La révision `20261212_1200_index_elargi` pose les drapeaux d'indexation sémantique
(`org_instructions`, `user_account_profile`, `project_file_texts`) et la table
`profile_embeddings`.

Le démarrage pose le même fragment (`embeddings.INDEX_ELARGI`) : la révision doit le
poser sur une base d'AVANT, ne rien faire sur une base que le démarrage a servie, et le
retirer au retour arrière. AUCUN rattrapage : procédures, fiches et textes de fichier
EXISTANTS n'entrent pas dans la file (défaut FALSE) — seule une écriture lève le drapeau.
Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261210_1910_lect_sans_truncate"
_REVISION = "20261212_1200_index_elargi"
_TABLES = ("org_instructions", "project_file_texts", "user_account_profile")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        cols = c.execute(
            "SELECT table_name, column_default FROM information_schema.columns "
            "WHERE column_name = 'embed_dirty' AND table_name = ANY(%s) "
            "ORDER BY table_name", (list(_TABLES),)).fetchall()
        table = c.execute("SELECT to_regclass('profile_embeddings') IS NOT NULL").fetchone()
    return [(t, d) for t, d in cols], table[0]


_POSE = ([("org_instructions", "false"), ("project_file_texts", "false"),
          ("user_account_profile", "false")], True)
_ABSENT = ([], False)


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant, estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP TABLE profile_embeddings")
        for t in _TABLES:
            c.execute(f"ALTER TABLE {t} DROP COLUMN embed_dirty")
        c.execute("INSERT INTO user_account_profile (sub, profile) "
                  "VALUES ('u-avant', '{\"role\": \"x\"}')")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_et_le_retour_arriere_retire(base_d_avant):
    import psycopg
    from alembic import command

    assert _etat(base_d_avant) == _ABSENT
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSE
    with psycopg.connect(base_d_avant) as c:
        # Une fiche d'avant N'entre PAS dans la file : aucun rattrapage de l'existant.
        assert c.execute("SELECT embed_dirty FROM user_account_profile "
                         "WHERE sub = 'u-avant'").fetchone()[0] is False
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _ABSENT
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSE


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSE
