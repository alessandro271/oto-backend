"""La révision `20261201_1720_agents_sans_office`, jouée sur une vraie base.

1. Les partages d'org d'un agent posés d'office en écriture (marque de la révision 0035,
   marque de l'ancien réglage d'org) passent en `viewer`/`read`, marque gardée, et
   chacun s'écrit au journal `partages_d_agents_rabattus` ; un partage posé par une
   personne, un partage d'équipe, un partage déjà en lecture, et le partage d'org
   marqué d'un objet qui n'est pas un agent ne bougent pas. Le compte à blanc
   (`db.agents_sans_office.compter_a_blanc`) annonce, avant, exactement ce qu'elle rabat,
   et rejoué après, rend zéro à rabattre et zéro réglage.
2. Les clés `agent` et `preset_agent` sortent de `orgs.default_sharing` ; `app` reste ;
   un réglage vidé devient NULL ; une valeur qui n'est pas un objet n'est pas touchée.
3. Rejouée, elle ne change plus rien (le journal non plus) ; son retour arrière lève.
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
    ("runner_trigger", "9108", "org", "30", "editor", "u-admin"),   # reposé par un admin
]
#: Les agents (id, propriétaire, forfait prêté) : 9101 rabattu et prêté ; 9104 partagé à
#: l'org par son propriétaire et 9108 par un admin restent en écriture.
_AGENTS = [(9101, "u-proprio", "claude-sonnet-5"), (9102, "u-proprio", None),
           (9103, "u-proprio", None), (9104, "u-proprio", None), (9108, "u-proprio", None)]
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


def _journal(c) -> list[tuple]:
    return [(r["agent_id"], r["org_id"], r["role_avant"], r["permission_avant"],
             r["marque"], r["rabattu_le"] is not None)
            for r in c.execute("SELECT * FROM partages_d_agents_rabattus "
                               "WHERE agent_id LIKE '91__' ORDER BY agent_id").fetchall()]


def _reglages(c, orgs: list[int]) -> list:
    lus = {r["id"]: r["default_sharing"] for r in c.execute(
        "SELECT id, default_sharing FROM orgs WHERE id = ANY(%s)", (orgs,)).fetchall()}
    return [lus[o] for o in orgs]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    from alembic import command
    with _connexion(pg_module_dsn) as c:
        c.execute("DELETE FROM resource_grants WHERE resource_id LIKE '91__'")
        c.execute("DELETE FROM runner_triggers WHERE id BETWEEN 9100 AND 9199")
        for tid, proprio, prete in _AGENTS:
            c.execute("INSERT INTO runner_triggers (id, org_id, sub, procedure, tools, "
                      "forfait_prete_model) VALUES (%s, 1, %s, 'veille', '[]'::jsonb, %s)",
                      (tid, proprio, prete))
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
    from oto_mcp.db import agents_sans_office
    dsn, orgs, avant = base_d_avant
    # Le compte à blanc, avant : 3 agents, 2 orgs, et les 4 réglages qui portent une clé
    # d'agent — rien n'est écrit.
    assert agents_sans_office.compter_a_blanc() == {
        "agents": 3, "orgs": 2, "pretes": 1, "reglages": 4,
        "restes_proprietaire": 1, "restes_autres": 1}
    with _connexion(dsn) as c:
        assert _partages(c) == avant
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        apres = _partages(c)
        reglages = _reglages(c, orgs)
        journal = _journal(c)
    for rid in _RABATTUS:
        rt, pt, pid, _, _, par = avant[rid]
        assert apres[rid] == (rt, pt, pid, "viewer", "read", par), rid
    for rid in set(avant) - _RABATTUS:
        assert apres[rid] == avant[rid], rid
    assert reglages == [apres for _, apres in _REGLAGES]
    # Le journal : chaque partage rabattu, son org, ce qu'il donnait avant, sa marque.
    assert journal == [("9101", 10, "editor", "write", _M0035, True),
                       ("9102", 20, "editor", "write", _M0035, True),
                       ("9103", 20, "editor", "write", _REGLAGE, True)]
    # Rejoué après : plus rien à rabattre, aucun réglage à nettoyer ; ce qui reste en
    # écriture n'a pas bougé.
    assert agents_sans_office.compter_a_blanc() == {
        "agents": 0, "orgs": 0, "pretes": 0, "reglages": 0,
        "restes_proprietaire": 1, "restes_autres": 1}

    # Rejouée, elle ne change plus rien.
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        assert _partages(c) == apres
        assert _reglages(c, orgs) == reglages
        assert _journal(c) == journal


def test_le_retour_arriere_leve(base_d_avant):
    from alembic import command
    command.stamp(_alembic(), _REVISION)
    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _PRECEDENTE)


def test_la_commande_a_blanc_n_imprime_que_des_nombres(monkeypatch, capsys):
    """`oto-mcp maintenance agents-sans-office` : le compte du même critère que la
    révision, des nombres seuls ; une lecture en échec sort en 2."""
    from oto_mcp import maintenance
    from oto_mcp.db import agents_sans_office
    monkeypatch.setattr(agents_sans_office, "compter_a_blanc",
                        lambda: {"agents": 101, "orgs": 7, "pretes": 3, "reglages": 2,
                                 "restes_proprietaire": 5, "restes_autres": 1})
    assert maintenance.main(["agents-sans-office"]) == maintenance.AGENTS_SANS_OFFICE_FAIT
    assert capsys.readouterr().out == ("agents=101 orgs=7 pretes=3 reglages=2 "
                                       "restes_proprietaire=5 restes_autres=1\n")

    def _panne():
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(agents_sans_office, "compter_a_blanc", _panne)
    assert maintenance.main(["agents-sans-office"]) == maintenance.AGENTS_SANS_OFFICE_ERREUR


def test_la_revision_et_le_compte_partagent_le_meme_critere():
    """Un seul choix de lignes : ce que le compte annonce est ce que la révision rabat."""
    from alembic.script import ScriptDirectory
    from oto_mcp.db import agents_sans_office as aso
    rev = ScriptDirectory.from_config(_alembic()).get_revision(_REVISION).module
    assert rev.RABATTRE_ET_JOURNALISER is aso.RABATTRE_ET_JOURNALISER
    choix = aso.partages_choisis("resource_id").split(" WHERE ", 1)[1]
    assert choix in aso.RABATTRE_ET_JOURNALISER and choix in aso.COMPTER
    assert aso.REGLAGES_A_NETTOYER in rev.RETIRER_LES_CLES_D_AGENT
    assert aso.REGLAGES_A_NETTOYER in aso.COMPTER
