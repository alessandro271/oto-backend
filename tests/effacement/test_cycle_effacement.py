"""Le cycle d'un effacement, de la commande au reçu (docs/effacement-d-org.md).

Sur une vraie base : le back de l'exploitant commande l'effacement par la route de
service (une ligne d'abonnement « active » ne le retient pas : le cœur ne connaît ni plan
ni paiement), la commande suspend l'org, l'annulation la rouvre ; puis le travail de fond,
au terme du délai, purge, écrit le reçu et retire de la demande ce qui était personnel.
Les gestes HORS base (stockage, Unipile, Logto, archives du journal) sont remplacés :
chacun a son banc.
"""
from __future__ import annotations

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from oto_mcp import org_store  # noqa: E402
from oto_mcp.capabilities import org_erasure as cap  # noqa: E402
from oto_mcp.capabilities._types import AuthzDenied, RawCtx, ResolvedCtx  # noqa: E402
from oto_mcp.effacement import demandes, externes, travail  # noqa: E402

TITULAIRE, MEMBRE, AUTRE = "cycle-titulaire", "cycle-membre", "cycle-autre"
SERVICE = ResolvedCtx(sub="service:exploitant", org_id=None, role="service:commerce")


@pytest.fixture(scope="module")
def base(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        for s in (TITULAIRE, MEMBRE, AUTRE):
            c.execute("INSERT INTO users (sub, email) VALUES (%s, %s)", (s, f"{s}@exemple.test"))
        o = c.execute("INSERT INTO orgs (name, created_by) VALUES ('cycle', %s) RETURNING id",
                      (TITULAIRE,)).fetchone()["id"]
        autre = c.execute("INSERT INTO orgs (name) VALUES ('ailleurs') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO org_members (org_id, sub, org_role) VALUES (%s, %s, 'org_admin'),"
                  " (%s, %s, 'org_member'), (%s, %s, 'org_admin')",
                  (o, TITULAIRE, o, MEMBRE, autre, AUTRE))
        c.execute("INSERT INTO projects (owner_type, owner_id, name) VALUES ('org', %s, 'p')",
                  (str(o),))
        # Une ligne de la table de facturation figée : elle ne retient plus rien.
        c.execute("INSERT INTO org_subscriptions (org_id, plan, status) VALUES (%s, 'pro', "
                  "'active')", (o,))
    yield {"dsn": pg_module_dsn, "org": o}


@pytest.fixture
def ouvert(monkeypatch):
    # Une instance qui purge : sans l'interrupteur, la commande est refusée.
    monkeypatch.setenv(travail.ENV_ACTIF, "1")


def _op(op, org_id, **kw):
    return cap._org_erasure(SERVICE, cap.OrgErasureInput(op=op, org_id=org_id, **kw))


def test_une_instance_qui_ne_purge_pas_refuse_la_commande(base, monkeypatch):
    monkeypatch.delenv(travail.ENV_ACTIF, raising=False)
    with pytest.raises(AuthzDenied) as e:
        _op("request", base["org"])
    assert e.value.code == "erasure_disabled"


def test_la_commande_suspend_l_org_et_fixe_la_purge(base, ouvert):
    assert _op("plan", base["org"])["plan"]
    out = _op("request", base["org"], reason="demande RGPD n° 42")
    d = out["erasure"]
    assert d["state"] == "scheduled" and d["reason"] == "demande RGPD n° 42"
    assert d["scheduled_for"] is not None and d["plan"]
    assert org_store.get_org_suspension(base["org"]) is not None
    assert _op("status", base["org"])["erasure"]["id"] == d["id"]
    with pytest.raises(AuthzDenied) as e:
        _op("request", base["org"])
    assert e.value.code == "erasure_pending"


def test_annuler_rouvre_l_org(base, ouvert):
    out = _op("cancel", base["org"])
    assert out["erasure"]["state"] == "cancelled"
    assert org_store.get_org_suspension(base["org"]) is None
    with pytest.raises(AuthzDenied) as e:
        _op("cancel", base["org"])
    assert e.value.code == "no_pending_erasure"


def test_l_org_reste_suspendue_tant_que_l_effacement_est_commande(base, ouvert):
    from oto_mcp.capabilities import org_suspension as susp
    _op("request", base["org"])
    with pytest.raises(AuthzDenied) as e:
        susp._org_suspension(ResolvedCtx(sub="operateur", org_id=None, role="member"),
                             susp.OrgSuspensionInput(op="resume", org_id=base["org"]))
    assert e.value.code == "erasure_scheduled"
    assert org_store.get_org_suspension(base["org"]) is not None
    # Le message servi aux membres dit « suppression », pas « prendre un plan ».
    from oto_mcp import org_suspension as garde
    assert "en cours de suppression" in garde.message(base["org"])


def test_sans_l_interrupteur_le_travail_n_ecrit_rien(base, monkeypatch):
    monkeypatch.delenv(travail.ENV_ACTIF, raising=False)
    d = demandes.vivante(base["org"])
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() - interval '1 second' "
                  "WHERE id = %s", (d["id"],))
    assert travail.passer() == {"actif": False, "a_faire": [d["id"]]}
    assert demandes.lire(d["id"])["state"] == "scheduled"
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() + interval '7 days' "
                  "WHERE id = %s", (d["id"],))


def test_le_travail_purge_au_terme_du_delai_puis_retire_le_personnel(base, monkeypatch):
    monkeypatch.setenv(travail.ENV_ACTIF, "1")
    d = demandes.vivante(base["org"])
    # Avant le terme : rien ne bouge.
    monkeypatch.setattr(externes, "supprimer_objets", lambda cles: len(cles))
    monkeypatch.setattr(externes, "liberer_sieges_unipile", lambda o: {"rendus": 0})
    monkeypatch.setattr(externes, "supprimer_organisation_logto", lambda i: False)
    supprimes = []
    monkeypatch.setattr(externes, "supprimer_comptes_de_connexion",
                        lambda subs: supprimes.extend(subs) or {"supprimes": len(subs)})
    monkeypatch.setattr(travail.archives, "reecrire", lambda *a, **kw: {"mois_lus": 0})
    from oto_mcp import media_store
    monkeypatch.setattr(media_store, "public_base", lambda: "https://stockage.exemple.test")
    monkeypatch.setattr(media_store, "client_et_seau", lambda: (None, "seau"))
    assert travail.passer() == {"expirees": 0, "terminees": 0, "en_attente": 0, "echecs": 0}
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET scheduled_for = NOW() - interval '1 second' "
                  "WHERE id = %s", (d["id"],))
    # Les comptes de connexion partent, puis la base ATTEND l'échéance des jetons émis.
    assert travail.passer()["en_attente"] == 1
    assert sorted(supprimes) == sorted([TITULAIRE, MEMBRE])
    from datetime import datetime, timedelta, timezone
    il_y_a_2h = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with psycopg.connect(base["dsn"], autocommit=True) as c:
        c.execute("UPDATE org_erasures SET receipt = jsonb_set(receipt, '{comptes,le}', "
                  "to_jsonb(%s::text)) WHERE id = %s", (il_y_a_2h, d["id"]))
    assert travail.passer()["terminees"] == 1
    fin = demandes.lire(d["id"])
    assert fin["state"] == "done"
    assert fin["snapshot"] is None
    assert fin["receipt"]["repetition"]["lignes"] > 0
    assert fin["receipt"]["base"]["total"] > 0
    with psycopg.connect(base["dsn"], row_factory=dict_row) as c:
        assert c.execute("SELECT count(*) AS n FROM projects WHERE owner_type = 'org' "
                         "AND owner_id = %s", (str(base["org"]),)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = ANY(%s)",
                         ([TITULAIRE, MEMBRE],)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = %s",
                         (AUTRE,)).fetchone()["n"] == 1
    # Le commerce voit l'effacement fini, l'acquitte, et ne le revoit plus.
    assert [e["id"] for e in demandes.pour_le_commerce()] == [d["id"]]
    assert cap._acquitter(SERVICE, cap.CommerceAckInput(erasure_id=d["id"]))
    assert demandes.pour_le_commerce() == []
    with pytest.raises(AuthzDenied) as e:
        _op("request", base["org"])
    assert e.value.code == "already_erased"


def test_seul_le_service_commande_l_effacement():
    """Un geste de service : aucune face MCP, une seule route, sous `/api/service/`, à
    l'identité de service seule. Le parcours par lien (demande d'un admin, confirmation
    du titulaire) n'existe plus."""
    from oto_mcp.capabilities import registry
    from oto_mcp.capabilities._authz import accepts_service
    cles = {c.key for c in registry.CAPABILITIES}
    assert not cles & {"org.erasure", "org.erasure_confirm"}
    c = next(c for c in registry.CAPABILITIES if c.key == "service.org.erasure")
    assert c.mcp is None and accepts_service(c.authz)
    assert [(b.verb, b.path) for b in c.rest_bindings()] == [
        ("POST", "/api/service/orgs/{id}/erasure")]
    with pytest.raises(AuthzDenied) as e:
        c.authz(RawCtx(sub="un-compte"), None)
    assert e.value.code == "service_required"
