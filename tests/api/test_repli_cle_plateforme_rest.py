"""Le réglage du repli sur la clé de PLATEFORME, SUR LES ROUTES, la console et une vraie
base (19/11/2026, `docs/repli-cle-plateforme.md`).

1. Interrupteur ÉTEINT (`OTO_REPLI_CLE_PLATEFORME_PERMIS` absent ou non) : RIEN de neuf
   n'est servi ni écrit — `…/platform-key-fallback` répond comme une route absente (404),
   absente de l'OpenAPI ; `GET …/model-subscriptions/{family}` ne porte aucun champ
   `platform_key_fallback*` ; la console `oto_org_settings` ne connaît pas l'option ;
2. interrupteur ALLUMÉ au montage : `GET` (membre) et `PUT` (org_admin)
   `…/{family}/platform-key-fallback` lisent et règlent le réglage, et lui seul ;
3. une instance qui l'éteint sans redémarrer : les routes encore montées répondent 404,
   sans rien lire ni écrire.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

_F = "claude_subscription"
_ENV = "OTO_REPLI_CLE_PLATEFORME_PERMIS"
_CHAMPS = ("platform_key_fallback", "platform_key_fallback_permitted",
           "platform_key_fallback_set_by", "platform_key_fallback_set_at")


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@repli.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture
def permis(monkeypatch):
    def poser(valeur):
        if valeur is None:
            monkeypatch.delenv(_ENV, raising=False)
        else:
            monkeypatch.setenv(_ENV, valeur)
    poser(None)
    return poser


@pytest.fixture
def monter(live, permis):
    """Monte les routes SOUS l'interrupteur donné : le `gate` se lit au montage."""
    from oto_mcp.api import routes as api_routes

    def monte(valeur):
        permis(valeur)
        return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                                  mcp_instance=None)))
    return monte


@pytest.fixture
def org(live):
    import uuid

    from oto_mcp import db, org_store
    n = uuid.uuid4().hex[:6]
    admin, membre = f"usr_rp_admin_{n}", f"usr_rp_membre_{n}"
    for sub in (admin, membre):
        db.upsert_user(sub, email=f"{sub}@repli.invalid", name=sub)
    oid = org_store.create_org(f"Org du repli {n}", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    org_store.add_org_member(oid, membre, "org_member")
    return {"id": oid, "admin": admin, "membre": membre,
            "route": f"/api/orgs/{oid}/model-subscriptions/{_F}",
            "plateforme": f"/api/orgs/{oid}/model-subscriptions/{_F}/platform-key-fallback"}


# ── 1. interrupteur ÉTEINT : rien de neuf ──────────────────────────────────────

@pytest.mark.parametrize("valeur", [None, "", "0", "off"])
def test_eteint_la_route_est_absente_et_rien_ne_s_ecrit(monter, org, valeur):
    from oto_mcp.db import org_subscription_pool as P
    client = monter(valeur)
    for qui in (org["admin"], org["membre"]):
        assert client.get(org["plateforme"], headers=_h(qui)).status_code == 404
        for v in (True, False):
            r = client.put(org["plateforme"], json={"platform_key_fallback": v},
                           headers=_h(qui))
            assert r.status_code == 404, r.text
    assert P.get_mode(org["id"], _F) is None, "aucune ligne écrite"


@pytest.mark.parametrize("valeur", [None, "1"])
def test_la_lecture_du_plafond_ne_porte_jamais_le_reglage(monter, org, valeur):
    """Le GET du plafond sert exactement les champs d'avant, quelle que soit l'instance :
    le réglage a sa propre route."""
    lu = monter(valeur).get(org["route"], headers=_h(org["membre"]))
    assert lu.status_code == 200, lu.text
    assert not [c for c in lu.json() if c.startswith("platform_key_fallback")]


def test_eteint_ni_schema_ni_chemin_dans_l_openapi(permis):
    import json

    from oto_mcp import openapi
    from oto_mcp.capabilities.orgs import model_subscriptions as ms
    permis(None)
    doc = openapi.build()
    assert not [p for p in doc["paths"] if p.endswith("/platform-key-fallback")]
    assert "platform_key_fallback" not in json.dumps(doc), "aucun mot du réglage servi"
    assert "platform-key-fallback" not in json.dumps(doc)
    plafond = ms.OrgPlafond.model_json_schema()["properties"]
    assert not [c for c in plafond if c.startswith("platform_key_fallback")]
    permis("1")
    allume = openapi.build()
    (chemin,) = [p for p in allume["paths"] if p.endswith("/platform-key-fallback")]
    for verbe in ("get", "put"):
        refus = allume["paths"][chemin][verbe]["responses"]["404"]
        assert "`not_found`" in refus["description"]
    assert "platform_key_fallback" in json.dumps(allume["paths"][chemin]["get"]["responses"]["200"])


@pytest.mark.parametrize("valeur", [None, "1"])
def test_la_console_ne_connait_pas_l_option(live, org, permis, valeur):
    """Sur AUCUNE instance la console `oto_org_settings` ne porte le réglage : son schéma
    et sa description sont ceux d'avant, et `get` ne le rend pas."""
    from oto_mcp.capabilities import org_console as oc
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.registry import CAPABILITIES
    permis(valeur)
    assert "platform_key_fallback" not in oc.OrgSettingsInput.model_fields
    (console,) = [c for c in CAPABILITIES if c.key == "org.settings.console"]
    assert "platform_key_fallback" not in console.description
    lu = oc._org_settings(ResolvedCtx(sub=org["admin"], org_id=org["id"]),
                          oc.OrgSettingsInput(op="get", domain="model_subscriptions",
                                              org_id=org["id"], family=_F))
    assert not [c for c in lu if c.startswith("platform_key_fallback")]


def test_les_textes_de_api_fallback_sont_ceux_d_avant():
    """Le repli sur la clé de l'org ne nomme pas la clé de plateforme : ses textes ne
    changent pas avec elle."""
    from oto_mcp.capabilities.orgs import model_subscriptions as ms
    from oto_mcp.capabilities.registry import CAPABILITIES
    (cap,) = [c for c in CAPABILITIES if c.key == "org.model_subscriptions.set_api_fallback"]
    textes = (cap.description,
              ms.SetOrgRepliInput.model_fields["api_fallback"].description,
              ms.OrgPlafond.model_fields["api_fallback"].description)
    assert not [t for t in textes if "platform" in t]


# ── 2. interrupteur ALLUMÉ au montage ──────────────────────────────────────────

def test_allume_un_admin_le_regle_et_un_membre_le_lit(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    client = monter("1")
    lu = client.get(org["plateforme"], headers=_h(org["membre"]))
    assert lu.status_code == 200, lu.text
    assert lu.json() == {"org_id": org["id"], "family": _F, "platform_key_fallback": False,
                         "platform_key_fallback_set_by": None,
                         "platform_key_fallback_set_at": None}
    avant = P.repli_api_actif(org["id"], _F)

    r = client.put(org["plateforme"], json={"platform_key_fallback": True},
                   headers=_h(org["admin"]))

    assert r.status_code == 200, r.text
    corps = r.json()
    assert corps["platform_key_fallback"] is True
    assert corps["platform_key_fallback_set_by"] == org["admin"]
    assert corps["platform_key_fallback_set_at"]
    assert P.repli_api_actif(org["id"], _F) is avant, "un geste par réglage"
    assert client.get(org["plateforme"],
                      headers=_h(org["membre"])).json()["platform_key_fallback"] is True


def test_allume_un_MEMBRE_ne_le_regle_pas(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    client = monter("1")
    r = client.put(org["plateforme"], json={"platform_key_fallback": True},
                   headers=_h(org["membre"]))
    assert r.status_code == 403, r.text
    assert P.get_mode(org["id"], _F) is None


def test_allume_famille_inconnue_400(monter, org):
    r = monter("1").put(
        f"/api/orgs/{org['id']}/model-subscriptions/anthropic/platform-key-fallback",
        json={"platform_key_fallback": True}, headers=_h(org["admin"]))
    assert r.status_code == 400 and r.json()["error"] == "unknown_family"


def test_allume_un_corps_sans_booleen_est_refuse(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    client = monter("1")
    for corps in ({}, {"platform_key_fallback": "peut-être"}):
        r = client.put(org["plateforme"], json=corps, headers=_h(org["admin"]))
        assert r.status_code in (400, 422), r.text
    assert P.get_mode(org["id"], _F) is None


# ── 3. éteint APRÈS le montage ─────────────────────────────────────────────────

def test_eteint_apres_le_montage_les_routes_repondent_absentes(monter, permis, org):
    from oto_mcp.db import org_subscription_pool as P
    client = monter("1")
    permis(None)
    assert client.get(org["plateforme"], headers=_h(org["membre"])).status_code == 404
    for v in (True, False):
        r = client.put(org["plateforme"], json={"platform_key_fallback": v},
                       headers=_h(org["admin"]))
        assert r.status_code == 404, r.text
    assert P.get_mode(org["id"], _F) is None, "aucune ligne écrite"
