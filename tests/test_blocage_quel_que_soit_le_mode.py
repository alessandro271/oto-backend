"""Un blocage de dépense posé sur une org refuse, QUEL QUE SOIT le mode du budget de crédits.

Le refus à crédits épuisés d'un exploitant passe par la liste des blocages de dépense
(`service.org.spend_blocks.put`, `docs/limites-de-depense.md`) : son back pose un blocage
`scope=org`, le cœur l'applique à chaque porte qui sert une clé refacturée. Ce refus ne
doit dépendre en rien de `OTO_CREDITS_MODE` — ni de `report` (le défaut), ni de `off` :
le budget d'unités peut disparaître, le blocage reste.

Ce que ce fichier tient, pour chaque mode, sur une vraie base (la liste est posée par la
face de service, relue par le cache des portes) :
- l'outil (MCP, REST, `oto_call`, agent hébergé, agent intégré : tous passent par le
  résolveur) sur la clé de plateforme ET sur celle du tenant primaire : refus nommé
  selon la cause du blocage (`daily_spend_limit` | `credits_exhausted`), sans réserver
  au budget ;
- l'outil appelé par l'endpoint ANONYME d'un projet publié (`resolve_anon`), sur les
  mêmes clés : le blocage de l'org propriétaire le refuse aussi ;
- le tour de modèle d'un agent hébergé : 429 `daily_spend_limit` ;
- l'agent intégré, avant le flux et en plein flux : `daily_spend_limit` ;
- la clé de l'org reste servie (le contrefactuel) ;
- la liste vide (`[]`) lève le blocage : chaque porte repasse.
"""
from __future__ import annotations

import pathlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from oto_mcp import access, db, session_org, tenancy
from oto_mcp.access import credits, limite_du_jour
from oto_mcp.capabilities import registry
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.db._conn import _connect
from oto_mcp.mcp_errors import McpError

MODES = ("report", "off")


def _org() -> int:
    with _connect() as conn:
        return conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                            (f"org-{uuid.uuid4().hex[:8]}",)).fetchone()["id"]


def _poser(org_id: int, blocks: list[dict]) -> dict:
    """Le geste du back de l'exploitant : la face de service, comme en REST."""
    cap = next(c for c in registry.CAPABILITIES if c.key == "service.org.spend_blocks.put")
    ctx = ResolvedCtx(sub="service:m2m-commerce", org_id=None, role="service:commerce")
    return cap.handler(ctx, cap.Input(org_id=org_id, blocks=blocks))


CAUSES = {"daily_limit": "daily_spend_limit", "credits_exhausted": "credits_exhausted"}


def _bloquer_l_org(org_id: int, cause: str | None = None) -> None:
    """Sans cause : le geste d'aujourd'hui (une limite du jour)."""
    fin = datetime.now(timezone.utc) + timedelta(hours=20)
    bloc = {"scope": "org", "until": fin.isoformat()}
    if cause is not None:
        bloc["cause"] = cause
    _poser(org_id, [bloc])


def _barreau(rang: str):
    if rang == "platform":
        return SimpleNamespace(mode="platform", entity_type="platform", entity_id="",
                               account=None,
                               payload={"secret": "CLE-PLATEFORME", "label": "env",
                                        "daily_quota": None})
    if rang == "tenant":
        return SimpleNamespace(mode="tenant", entity_type="tenant",
                               entity_id=tenancy.primary_slug(), account=None,
                               payload="CLE-TENANT-PRIMAIRE")
    return SimpleNamespace(mode=rang, entity_type=rang, entity_id="x", account=None,
                           payload="CLE-PROPRE")


@pytest.fixture
def banc(live, monkeypatch, request):
    """Une org neuve, le mode des crédits posé, la cascade court-circuitée sur le barreau
    voulu ; le budget d'unités ENREGISTRE ce qu'on lui demande (un refus n'en laisse rien)."""
    mode = request.param
    monkeypatch.setenv("OTO_CREDITS_MODE", mode)
    monkeypatch.delenv("OTO_CREDITS_MODE_FUNCTIONS", raising=False)
    assert credits.mode() == mode
    etat = {"rang": "platform", "org": _org(), "budget": []}
    monkeypatch.setattr(access.chain_shadow, "barreau_gagnant",
                        lambda *a, **k: _barreau(etat["rang"]))
    monkeypatch.setattr(access, "cascade_winner", lambda *a, **k: _barreau(etat["rang"]))
    monkeypatch.setattr(access, "_is_multi_account", lambda p, o: False)
    monkeypatch.setattr(session_org, "current_call_instance", lambda: None)
    monkeypatch.setattr(access, "project_pinned_instance", lambda p, *a: None)
    monkeypatch.setattr(access, "current_org", lambda sub: etat["org"])
    monkeypatch.setattr(access.tenant_budget, "enforce", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_usage_today", lambda sub, p: 0)
    vrai = credits.reserver
    monkeypatch.setattr(credits, "reserver",
                        lambda *a: etat["budget"].append(("outil", *a)) or vrai(*a))
    monkeypatch.setattr(limite_du_jour, "_cache",
                        {"par_org": {}, "lu_a": None, "lue": False, "alerte_a": None})
    return etat


def _resoudre(sub: str = "u-1"):
    return access.resolve._resolve_credential_impl("serper", "auto", sub, check_usage=True)


def _refus_nomme(e, code: str = "daily_spend_limit") -> None:
    assert e.value.error.data["code"] == code
    assert e.value.error.data["scope"] == "org"


# ── l'outil : le résolveur, sur chaque clé refacturée ───────────────────────

@pytest.mark.parametrize("banc", MODES, indirect=True)
@pytest.mark.parametrize("rang", ["platform", "tenant"])
@pytest.mark.parametrize("cause", [None, *CAUSES])
def test_l_outil_est_refuse_sur_une_cle_refacturee(banc, rang, cause):
    banc["rang"] = rang
    assert _resoudre().key in ("CLE-PLATEFORME", "CLE-TENANT-PRIMAIRE")
    banc["budget"].clear()

    _bloquer_l_org(banc["org"], cause)
    for sub in ("u-1", "u-2"):  # chaque membre : le blocage vise toute l'org
        with pytest.raises(McpError) as e:
            _resoudre(sub)
        _refus_nomme(e, CAUSES[cause or "daily_limit"])
    assert banc["budget"] == [], "un refus ne réserve rien au budget d'unités"

    _poser(banc["org"], [])
    assert _resoudre().key in ("CLE-PLATEFORME", "CLE-TENANT-PRIMAIRE"), "levé par []"


# ── l'endpoint anonyme d'un projet publié ───────────────────────────────────

@pytest.mark.parametrize("banc", MODES, indirect=True)
@pytest.mark.parametrize("rang", ["platform", "tenant"])
@pytest.mark.parametrize("cause", [None, *CAUSES])
def test_l_endpoint_anonyme_est_refuse_sur_une_cle_refacturee(banc, rang, cause,
                                                              monkeypatch):
    """Un visiteur sans compte d'un projet publié appelle sur la clé que l'opérateur
    refacture à l'org propriétaire : le blocage de cette org le refuse, comme chaque
    autre porte — il n'y a pas de personne, seul le blocage de l'org le touche."""
    from oto_mcp.access import resolve_anon
    banc["rang"] = rang
    monkeypatch.setattr(resolve_anon.cascade, "cascade_winner",
                        lambda *a, **k: _barreau(banc["rang"]))

    def anonyme():
        return access._resolve_credential_anon("serper", "auto", banc["org"])
    assert anonyme().key in ("CLE-PLATEFORME", "CLE-TENANT-PRIMAIRE")

    _bloquer_l_org(banc["org"], cause)
    with pytest.raises(McpError) as e:
        anonyme()
    _refus_nomme(e, CAUSES[cause or "daily_limit"])
    assert banc["budget"] == [], "un refus ne réserve rien au budget d'unités"

    _poser(banc["org"], [])
    assert anonyme().key in ("CLE-PLATEFORME", "CLE-TENANT-PRIMAIRE"), "levé par []"


@pytest.mark.parametrize("banc", MODES, indirect=True)
def test_l_endpoint_anonyme_garde_la_cle_de_l_org(banc, monkeypatch):
    from oto_mcp.access import resolve_anon
    banc["rang"] = "org"
    monkeypatch.setattr(resolve_anon.cascade, "cascade_winner",
                        lambda *a, **k: _barreau(banc["rang"]))
    _bloquer_l_org(banc["org"], "credits_exhausted")
    rc = access._resolve_credential_anon("serper", "auto", banc["org"])
    assert rc.key == "CLE-PROPRE" and rc.is_platform is False


@pytest.mark.parametrize("banc", MODES, indirect=True)
def test_la_cle_de_l_org_reste_servie(banc):
    banc["rang"] = "org"
    _bloquer_l_org(banc["org"])
    rc = _resoudre()
    assert rc.key == "CLE-PROPRE" and rc.is_platform is False


# ── le tour de modèle d'un agent hébergé ───────────────────────────────────

@pytest.mark.parametrize("banc", MODES, indirect=True)
def test_le_tour_d_un_agent_heberge_est_refuse(banc, monkeypatch):
    from oto_mcp.capabilities import runner_jobs
    monkeypatch.setattr(runner_jobs.db, "tentative_en_cours", lambda job, sub: {
        "org_id": banc["org"], "sub": "u-1", "attempts": 1, "run_id": "run-1",
        "model": "claude-sonnet-5", "cle_partagee": {"tentative": 1, "mode": "platform",
                                                      "depot": "anthropic"}})
    monkeypatch.setattr(runner_jobs.tours, "reserver_tour",
                        lambda *a, **k: banc["budget"].append(("tour", *a))
                        or {"held": True, "reserved": 10})
    ctx = SimpleNamespace(sub="worker-1")
    assert runner_jobs._reserver_un_tour(ctx, 5, 0, 1000)["ok"] is True
    banc["budget"].clear()

    _bloquer_l_org(banc["org"])
    with pytest.raises(AuthzDenied) as e:
        runner_jobs._reserver_un_tour(ctx, 5, 1, 1000)
    assert (e.value.status, e.value.code) == (429, "daily_spend_limit")
    assert banc["budget"] == []

    _poser(banc["org"], [])
    assert runner_jobs._reserver_un_tour(ctx, 5, 2, 1000)["ok"] is True


# ── l'agent intégré : avant le flux, puis à chaque appel au modèle ─────────

@pytest.mark.parametrize("banc", MODES, indirect=True)
def test_l_agent_integre_est_refuse(banc, monkeypatch):
    from oto_mcp.capabilities.copilot import cle as copilot_cle
    from oto_mcp.capabilities.copilot import routes
    from oto_mcp.capabilities.copilot.cle import Cle
    monkeypatch.setattr(routes.cles, "resoudre", lambda org, sub: Cle("sk", None, "platform"))
    monkeypatch.setattr(copilot_cle.tours, "reserver_tour",
                        lambda *a, **k: banc["budget"].append(("copilot", *a))
                        or {"held": True})
    ctx = ResolvedCtx(sub="u-1", org_id=banc["org"])
    _bloquer_l_org(banc["org"])

    with pytest.raises(AuthzDenied) as e:
        routes._limite_du_jour(ctx)
    assert (e.value.status, e.value.code) == (429, "daily_spend_limit")
    with pytest.raises(copilot_cle.SansCle) as e:
        copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000001", "u-1",
                             banc["org"], "claude-sonnet-5", 1000)
    assert (e.value.code, e.value.statut) == ("daily_spend_limit", 429)
    assert banc["budget"] == []

    _poser(banc["org"], [])
    assert routes._limite_du_jour(ctx) is None
    copilot_cle.reserver(Cle("sk", None, "platform"), "copilot:t:000002", "u-1",
                         banc["org"], "claude-sonnet-5", 1000)
    assert [x[0] for x in banc["budget"]] == ["copilot"]


# ── la porte ne lit pas le mode ─────────────────────────────────────────────

def test_la_porte_ne_lit_aucun_mode_du_budget():
    """Le refus vient de la liste seule : si la porte se mettait à lire le mode, le
    contrat « posé = refusé » dépendrait d'un réglage voué à disparaître."""
    src = pathlib.Path(limite_du_jour.__file__).read_text()
    for lecture in ("OTO_CREDITS_MODE", "credits.mode(", "mode_de(", "mode_du_modele("):
        assert lecture not in src, lecture
    # Le blocage est opposé AVANT le budget (qui, lui, lit le mode).
    corps = src[src.index("def reserver("):]
    assert corps.index("exiger_a_l_appel(sub, org, connecteur)") < corps.index(
        "credits.reserver(")
    porte = src[src.index("def exiger_a_l_appel("):src.index("def reserver(")]
    assert "exiger(sub, org)" in porte


def test_tout_chemin_qui_sert_la_cle_de_plateforme_passe_par_la_porte():
    """Garde statique : toute fonction du produit qui rend la clé de plateforme
    (`ResolvedCredential(…, True, "platform", …)`) passe par la porte du blocage. C'est
    ce qui manquait à l'endpoint anonyme d'un projet publié : il servait la clé sans
    elle. Et l'endpoint anonyme garde ses DEUX rangs refacturés (plateforme, tenant
    primaire)."""
    import re
    racine = pathlib.Path(limite_du_jour.__file__).parents[1]
    vus = 0
    for f in sorted(racine.rglob("*.py")):
        src = f.read_text()
        for m in re.finditer(r'ResolvedCredential\([^)]*?True,\s*"platform"', src, re.S):
            avant = src[:m.start()]
            fonction = avant[avant.rindex("\ndef "):]
            assert "limite_du_jour." in fonction, (
                f"{f.relative_to(racine)} sert la clé de plateforme sans la porte du "
                "blocage de dépense")
            vus += 1
    assert vus >= 2, "la garde ne voit plus les chemins qui servent la clé"
    anon = (racine / "access" / "resolve_anon.py").read_text()
    assert anon.count("limite_du_jour.exiger_a_l_appel(None, org_id, provider)") == 2
