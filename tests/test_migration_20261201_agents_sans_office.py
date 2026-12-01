"""La révision `20261201_1720_agents_sans_office`, jouée sur une vraie base.

1. Les partages d'org d'un agent posés d'office en écriture (marque de la révision 0035,
   marque de l'ancien réglage d'org) passent en `viewer`/`read`, marque gardée ; un
   partage posé par une personne, un partage d'équipe, un partage déjà en lecture, et
   le partage d'org marqué d'un objet qui n'est pas un agent ne bougent pas.
2. Les clés `agent` et `preset_agent` sortent de `orgs.default_sharing` ; `app` reste ;
   un réglage vidé devient NULL ; une valeur qui n'est pas un objet n'est pas touchée.
3. Rejouée, elle ne change plus rien ; son retour arrière lève.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261129_1200_lectures_sensibles"
_REVISION = "20261201_1720_agents_sans_office"
_M0035 = "migration:0035_agents_partages_a_l_org"
_REGLAGE = "reglage:partage_par_defaut"

#: (type, id, type de principal, principal, rôle, posé par) — l'état d'avant.
_AVANT = [
    ("runner_trigger", "9101", "org", "10", "editor", _M0035),      # rabattu
    ("runner_trigger", "9102", "org", "20", "editor", _M0035),      # rabattu
    ("runner_trigger", "9103", "org", "20", "editor", _REGLAGE),    # rabattu
    ("runner_trigger", "9104", "org", "20", "editor", "u-proprio"),  # nommé : intact
    ("runner_trigger", "9105", "group", "7", "editor", _M0035),     # équipe : intact
    ("runner_trigger", "9106", "org", "30", "viewer", _REGLAGE),    # lecture : intact
    ("app", "9107", "org", "30", "editor", _REGLAGE),               # une app : intacte
]
_RABATTUS = {"9101", "9102", "9103"}

#: (réglage stocké avant, réglage attendu après).
_REGLAGES = [
    ({"agent": "lecture"}, None),
    ({"agent": "lecture", "app": "ecriture"}, {"app": "ecriture"}),
    ({"preset_agent": "refuse"}, None),
    ({"agent": "aucun", "preset_agent": "refuse", "app": "lecture"}, {"app": "lecture"}),
    ({"app": "lecture"}, {"app": "lecture"}),
    (None, None),
    ("lecture", "lecture"),
]


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _connexion(dsn):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def _partages(c) -> dict:
    return {r["resource_id"]: (r["resource_type"], r["principal_type"], r["principal_id"],
                               r["role"], r["permission"], r["granted_by"])
            for r in c.execute("SELECT * FROM resource_grants "
                               "WHERE resource_id LIKE '91__'").fetchall()}


def _reglages(c, orgs: list[int]) -> list:
    lus = {r["id"]: r["default_sharing"] for r in c.execute(
        "SELECT id, default_sharing FROM orgs WHERE id = ANY(%s)", (orgs,)).fetchall()}
    return [lus[o] for o in orgs]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    from alembic import command
    with _connexion(pg_module_dsn) as c:
        c.execute("DELETE FROM resource_grants WHERE resource_id LIKE '91__'")
        for rt, rid, pt, pid, role, par in _AVANT:
            c.execute(
                "INSERT INTO resource_grants (resource_type, resource_id, principal_type, "
                "principal_id, permission, role, granted_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (rt, rid, pt, pid, "read" if role == "viewer" else "write", role, par))
        orgs = [c.execute("INSERT INTO orgs (name, default_sharing) "
                          "VALUES ('Réglage', %s::jsonb) RETURNING id",
                          (None if avant is None else json.dumps(avant),)
                          ).fetchone()["id"]
                for avant, _ in _REGLAGES]
        avant = _partages(c)
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, orgs, avant


def test_les_partages_d_office_passent_en_lecture_et_les_cles_d_agent_sortent(
        base_d_avant):
    from alembic import command
    dsn, orgs, avant = base_d_avant
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        apres = _partages(c)
        reglages = _reglages(c, orgs)
    for rid in _RABATTUS:
        rt, pt, pid, _, _, par = avant[rid]
        assert apres[rid] == (rt, pt, pid, "viewer", "read", par), rid
    for rid in set(avant) - _RABATTUS:
        assert apres[rid] == avant[rid], rid
    assert reglages == [apres for _, apres in _REGLAGES]

    # Rejouée, elle ne change plus rien.
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        assert _partages(c) == apres
        assert _reglages(c, orgs) == reglages


def test_le_retour_arriere_leve(base_d_avant):
    from alembic import command
    command.stamp(_alembic(), _REVISION)
    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _PRECEDENTE)
