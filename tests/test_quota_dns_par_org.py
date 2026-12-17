"""Le quota de résolutions DNS par org (`oto_mcp/quota_dns.py`, issue #2244).

La garde d'URL de la lib (`url_guard`) plafonne les fils de résolution par clé posée par l'hôte. Ces épreuves
tiennent deux choses :

1. **la garde** : une résolution faite PENDANT l'exécution d'un outil part avec une clé, l'org de l'appel —
   sur chaque chemin qui exécute un connecteur (appel MCP, appel relayé, capacité en fil et en boucle, fils lancés à
   la main) — et, là où le sub est connu, avec le compte de la personne, posé une fois au plus haut bloc. L'espion lit
   les clés là où la lib les lit (`RESOLUTION_SCOPE`, `RESOLUTION_ACCOUNT`, à la création de la résolution) ;
2. **le comportement** : une org qui sature son quota ne bloque pas la résolution d'une autre org ; un compte qui
   sature le sien, à travers ses orgs, ne bloque pas un autre compte.

Aucun accès réseau : `getaddrinfo` est remplacé là où la lib l'appelle.
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from oto.tools.common import url_guard

from oto_mcp import access, egress, quota_dns

_ADRESSE = "93.184.216.34"


def _reponse(port):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (_ADRESSE, port))]


class _Vues(list):
    """Les clés d'org vues, une par résolution ; `comptes`, les clés de compte vues, dans le même ordre."""

    def __init__(self):
        super().__init__()
        self.comptes: list = []


@pytest.fixture
def cles_vues(monkeypatch):
    """Chaque résolution lancée par la lib, avec la clé (et le compte, `.comptes`) qu'elle a lus dans le contexte de
    l'appelant ; `getaddrinfo` répond tout de suite."""
    vues = _Vues()
    origine = url_guard._Resolution.__init__

    def espion(self, *args, **kwargs):
        vues.append(kwargs.get("scope"))
        vues.comptes.append(kwargs.get("account"))
        origine(self, *args, **kwargs)

    monkeypatch.setattr(url_guard._Resolution, "__init__", espion)
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", lambda host, port, *a, **k: _reponse(port))
    return vues


def _nom() -> str:
    """Un nom jamais résolu avant : la lib n'attend pas une résolution déjà en cours."""
    return f"h{uuid.uuid4().hex[:12]}.example"


def _resoudre() -> set:
    """Ce qu'un connecteur fait sur le transport épinglé : une résolution par la garde."""
    return egress.resolved_addresses(_nom(), 443)


def _sans_cle_ni_none(vues: list, attendue: str) -> None:
    assert vues, "aucune résolution n'a eu lieu : l'épreuve ne prouve rien"
    assert None not in vues, f"une résolution est partie SANS clé : {vues}"
    assert set(vues) == {attendue}, vues


# ── 1. La garde : la clé est posée sur chaque chemin d'exécution ──────────────────

def test_sans_portee_la_lib_ne_voit_aucune_cle(cles_vues):
    """Le témoin : hors de toute exécution, aucune clé — l'espion voit bien ce que la lib lit."""
    _resoudre()
    assert cles_vues == [None]


def test_un_appel_mcp_resout_sous_l_org_de_l_appel(cles_vues, monkeypatch):
    """`CallContextMiddleware` : l'outil appelé résout sous l'org que l'appel a résolue."""
    from oto_mcp.middleware import call_context

    monkeypatch.setattr(access, "current_org", lambda sub: 4242)

    async def _rien(*a, **k):
        return []

    async def _aucun_refus(*a, **k):
        return None

    monkeypatch.setattr(call_context.run_org, "pin_for_call", _rien)
    monkeypatch.setattr(call_context.guide_run, "reprendre_run_du_jeton", _aucun_refus)
    monkeypatch.setattr(call_context.outils_du_travail, "exiger", _aucun_refus)
    monkeypatch.setattr(call_context.activation_gate, "require_active", _aucun_refus)
    monkeypatch.setattr(call_context.access_level_gate, "require_covered", _aucun_refus)
    monkeypatch.setattr(call_context.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(call_context.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(call_context, "current_user_sub_from_token", lambda: "sub-mcp")

    class _Msg:
        name = "fr_get"
        arguments: dict = {}

    class _Ctx:
        message = _Msg()

    async def _outil(_ctx):
        await asyncio.to_thread(_resoudre)          # un outil synchrone, au fil
        return _resoudre()                          # et dans la boucle

    asyncio.run(call_context.CallContextMiddleware().on_call_tool(_Ctx(), _outil))
    _sans_cle_ni_none(cles_vues, "4242")
    assert set(cles_vues.comptes) == {"sub-mcp"}, "le compte du jeton part avec chaque résolution"
    assert url_guard.RESOLUTION_SCOPE.get() is None, "la clé est rendue en sortie"
    assert url_guard.RESOLUTION_ACCOUNT.get() is None, "le compte est rendu en sortie"


def test_sous_un_appel_mcp_une_capacite_herite_du_compte_de_l_appel(cles_vues, monkeypatch):
    """Le compte se pose UNE fois, au plus haut bloc (l'appel MCP) : une capacité imbriquée résout sous l'org de son
    contexte, mais garde le compte de l'appel, même si son contexte nomme un autre sub."""
    from oto_mcp.capabilities._execution import execute
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.middleware import call_context

    monkeypatch.setattr(access, "current_org", lambda sub: 4242)

    async def _rien(*a, **k):
        return []

    async def _aucun_refus(*a, **k):
        return None

    monkeypatch.setattr(call_context.run_org, "pin_for_call", _rien)
    monkeypatch.setattr(call_context.guide_run, "reprendre_run_du_jeton", _aucun_refus)
    monkeypatch.setattr(call_context.outils_du_travail, "exiger", _aucun_refus)
    monkeypatch.setattr(call_context.activation_gate, "require_active", _aucun_refus)
    monkeypatch.setattr(call_context.access_level_gate, "require_covered", _aucun_refus)
    monkeypatch.setattr(call_context.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(call_context.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(call_context, "current_user_sub_from_token", lambda: "sub-mcp")

    class _Msg:
        name = "oto_sonde"
        arguments: dict = {}

    class _Ctx:
        message = _Msg()

    async def _outil(_ctx):
        return await execute(lambda ctx, inp: _resoudre(),
                             lambda: (ResolvedCtx(sub="sub-autre", org_id=31), None))

    asyncio.run(call_context.CallContextMiddleware().on_call_tool(_Ctx(), _outil))
    _sans_cle_ni_none(cles_vues, "31")
    assert cles_vues.comptes == ["sub-mcp"]


def test_un_appel_relaye_resout_sous_l_org_de_la_cible(cles_vues, monkeypatch):
    """`meta.executer_cible` (`oto_call`, recettes, fonctions, cascades, agent intégré) : la cible résout sous
    l'org où elle se résout, même appelée hors de tout appel MCP."""
    from fastmcp import FastMCP

    from oto_mcp.tools import meta

    monkeypatch.setattr(access, "current_org", lambda sub: 77)

    async def _rien(*a, **k):
        return []

    async def _aucun(*a, **k):
        return None

    monkeypatch.setattr(meta.call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(meta.run_org, "pin_for_call", _rien)
    monkeypatch.setattr(meta.outils_du_travail, "exiger", _aucun)
    monkeypatch.setattr(meta.activation_gate, "require_active", _aucun)
    monkeypatch.setattr(meta.access_level_gate, "require_covered", _aucun)
    monkeypatch.setattr(meta.lectures_garde, "avant", _aucun)
    monkeypatch.setattr(meta, "_trace_target_call", _aucun)
    monkeypatch.setattr(meta.connector_health, "suivre_appel", _aucun)
    monkeypatch.setattr(meta.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.redaction, "redact_result", lambda service, result: result)

    m = FastMCP("t-quota-dns")

    @m.tool
    def fr_sonde() -> dict:
        """Résout un nom, comme un connecteur sur le transport épinglé."""
        return {"n": len(_resoudre())}

    async def _go():
        outil = await m.get_tool("fr_sonde")
        return await meta.executer_cible(outil, "sub-relaye", "fr_sonde", "fr_sonde", {})

    issue = asyncio.run(_go())
    assert issue.ok, issue
    _sans_cle_ni_none(cles_vues, "77")
    assert set(cles_vues.comptes) == {"sub-relaye"}, "hors appel MCP, le relais pose le compte qu'il connaît"


@pytest.mark.parametrize("asynchrone", [False, True])
def test_une_capacite_resout_sous_l_org_de_son_contexte(cles_vues, asynchrone):
    """`capabilities._execution.execute` (REST et MCP) : au fil pour un handler sync, dans la boucle pour un
    handler async."""
    from oto_mcp.capabilities._execution import execute
    from oto_mcp.capabilities._types import ResolvedCtx

    def _prepare():
        return ResolvedCtx(sub="sub-capacite", org_id=31), None

    if asynchrone:
        async def handler(ctx, inp):
            return _resoudre()
    else:
        def handler(ctx, inp):
            return _resoudre()

    asyncio.run(execute(handler, _prepare))
    _sans_cle_ni_none(cles_vues, "31")
    assert cles_vues.comptes == ["sub-capacite"], "en REST, la capacité est le plus haut bloc : elle pose le compte"


def test_une_capacite_sans_org_garde_l_org_de_l_appel(cles_vues):
    """Une capacité dont le contexte ne porte pas d'org ne défait pas la clé de l'appel qui l'enveloppe."""
    from oto_mcp.capabilities._execution import execute
    from oto_mcp.capabilities._types import ResolvedCtx

    async def _go():
        with quota_dns.portee(5):
            await execute(lambda ctx, inp: _resoudre(),
                          lambda: (ResolvedCtx(sub="sub-capacite", org_id=None), None))

    asyncio.run(_go())
    _sans_cle_ni_none(cles_vues, "5")


def test_un_fil_lance_a_la_main_herite_de_la_cle(cles_vues):
    """Un exécuteur ne recopie pas le contexte : `dans_le_contexte` le fait, une copie par appel."""
    with quota_dns.portee(9), ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(quota_dns.dans_le_contexte(lambda _: _resoudre()), range(8)))
        pool.submit(quota_dns.dans_le_contexte(_resoudre)).result()
    _sans_cle_ni_none(cles_vues, "9")


def test_un_bloc_imbrique_herite_du_compte(cles_vues):
    """`portee(org)` sous un compte en place garde ce compte ; `portee(org, autre_sub)` aussi (le compte se pose une
    fois) ; un fil lancé par `dans_le_contexte` l'emporte ; en sortie, rien ne reste."""
    with quota_dns.portee(1, "sub-a"):
        with quota_dns.portee(2):
            _resoudre()
        with quota_dns.portee(3, "sub-b"):
            _resoudre()
        with quota_dns.portee(None), ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(quota_dns.dans_le_contexte(_resoudre)).result()
    assert list(cles_vues) == ["2", "3", "1"]
    assert cles_vues.comptes == ["sub-a", "sub-a", "sub-a"]
    assert url_guard.RESOLUTION_ACCOUNT.get() is None


def test_sans_sub_aucun_compte_n_est_pose(cles_vues, monkeypatch):
    """Un service de fond, une org seule : la clé d'org part, aucun compte."""
    from oto_mcp import scheduler

    monkeypatch.setattr(scheduler.db, "claim_due_scheduled_emails", lambda: [{"id": 1, "org_id": 44}])
    monkeypatch.setattr(scheduler, "_send_one", lambda row: _resoudre())
    assert scheduler._process_due_batch() == 1
    with quota_dns.portee(None, service="images_connues"):
        _resoudre()
    with quota_dns.portee(5):
        _resoudre()
    assert list(cles_vues) == ["44", "service:images_connues", "5"]
    assert cles_vues.comptes == [None, None, None]


def test_un_fil_nu_n_herite_de_rien(cles_vues):
    """Le témoin du précédent : sans `dans_le_contexte`, le fil part sans clé — c'est ce que la garde ferme."""
    with quota_dns.portee(9), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_resoudre).result()
    assert cles_vues == [None]


def test_une_cle_illisible_ne_laisse_aucun_releve_ouvert(monkeypatch):
    """La clé se lit AVANT le relevé du budget : une lecture qui lève n'ouvre aucun relevé, donc rien ne reste à
    régler ; l'erreur remonte, l'outil ne part pas."""
    from oto_mcp.middleware import call_context

    async def _rien(*a, **k):
        return []

    async def _aucun_refus(*a, **k):
        return None

    ouverts, regles = [], []
    monkeypatch.setattr(call_context.run_org, "pin_for_call", _rien)
    monkeypatch.setattr(call_context.guide_run, "reprendre_run_du_jeton", _aucun_refus)
    monkeypatch.setattr(call_context.outils_du_travail, "exiger", _aucun_refus)
    monkeypatch.setattr(call_context.activation_gate, "require_active", _aucun_refus)
    monkeypatch.setattr(call_context.access_level_gate, "require_covered", _aucun_refus)
    monkeypatch.setattr(call_context.budget, "ouvrir_appel", lambda *a, **k: ouverts.append(a))
    monkeypatch.setattr(call_context.access, "regler_echec", lambda *a, **k: regles.append(a))
    monkeypatch.setattr(call_context.access, "regler_appel", lambda *a, **k: regles.append(a))

    def _illisible():
        raise RuntimeError("base injoignable")

    monkeypatch.setattr(quota_dns, "cle_de_l_appel", _illisible)
    appele = []

    class _Msg:
        name = "fr_get"
        arguments: dict = {}

    class _Ctx:
        message = _Msg()

    async def _outil(_ctx):
        appele.append(True)

    with pytest.raises(RuntimeError, match="base injoignable"):
        asyncio.run(call_context.CallContextMiddleware().on_call_tool(_Ctx(), _outil))
    assert appele == [], "l'outil ne part pas sans sa clé"
    assert len(ouverts) == len(regles) == 0, "aucun relevé ouvert sans son règlement"


# ── Les points secondaires : une résolution chacun, sous la clé attendue ──────────

def test_un_retour_oauth_resout_sous_l_org_du_state(cles_vues, monkeypatch):
    from oto_mcp.auth import flow

    etat = flow.ReturnState(sub="sub-oauth", org=41, app="dashboard", connector="carte", jti="j", data={})
    monkeypatch.setattr(flow, "consume_state", lambda audience, data: True)

    def _finish(data, code):
        _resoudre()
        return {"account": None, "scope": "member"}

    retour = flow.OAuthReturn(audience="t-quota", callback_path="/t", label="T", default_card="carte",
                              read=lambda state: etat, finish=_finish, cards=lambda: ["carte"])
    flow.complete(retour, "sub-oauth", "code", "state")
    _sans_cle_ni_none(cles_vues, "41")
    assert cles_vues.comptes == ["sub-oauth"]


class _Requete:
    """Ce que les routes des liens scellés lisent de la requête."""
    path_params = {"token": "jeton"}
    headers: dict = {}


def test_un_lien_wttj_resout_sous_l_org_qu_il_scelle(cles_vues, monkeypatch):
    from oto_mcp.api import wttj

    monkeypatch.setattr(wttj.wttj_resume, "verify", lambda token: {"sub": "sub-wttj", "org": 42})
    monkeypatch.setattr(wttj, "_journal", lambda *a, **k: None)

    async def _open(payload, trace):
        _resoudre()
        return "https://cv.example/1"

    monkeypatch.setattr(wttj, "_open", _open)
    asyncio.run(wttj.resume_open(_Requete()))
    _sans_cle_ni_none(cles_vues, "42")


def test_un_lien_pennylane_firm_resout_sous_l_org_qu_il_scelle(cles_vues, monkeypatch):
    from oto_mcp.api import pennylane_firm

    monkeypatch.setattr(pennylane_firm.relais, "verifier", lambda token: {"sub": "sub-pl", "org": 43})
    monkeypatch.setattr(pennylane_firm, "_journaliser", lambda *a, **k: None)
    monkeypatch.setattr(pennylane_firm, "_json", lambda request, resultat: resultat)

    async def _deposer(request, payload, trace):
        _resoudre()
        return {"id": 1}

    monkeypatch.setattr(pennylane_firm, "_deposer", _deposer)
    asyncio.run(pennylane_firm.relay_receive(_Requete()))
    _sans_cle_ni_none(cles_vues, "43")


def test_un_email_differe_part_sous_l_org_de_sa_ligne(cles_vues, monkeypatch):
    from oto_mcp import scheduler

    monkeypatch.setattr(scheduler.db, "claim_due_scheduled_emails", lambda: [{"id": 1, "org_id": 44}])
    monkeypatch.setattr(scheduler, "_send_one", lambda row: _resoudre())
    assert scheduler._process_due_batch() == 1
    _sans_cle_ni_none(cles_vues, "44")


def test_une_tranche_jev_rows_resout_sous_l_org_du_job(cles_vues, monkeypatch):
    from oto_mcp import jev_jobs_worker
    from oto_mcp.access import credits as budget
    from oto_mcp.db import jev_jobs as db_jev
    from oto_mcp.tools import jev

    monkeypatch.setattr(jev_jobs_worker, "_gardes", lambda job: None)
    monkeypatch.setattr(jev_jobs_worker, "_facturer", lambda *a, **k: None)
    monkeypatch.setattr(budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(access, "regler_echec", lambda *a, **k: None)
    monkeypatch.setattr(db_jev, "finish_jev_job", lambda *a, **k: None)
    monkeypatch.setattr(jev, "preparer", lambda adresse, **k: _resoudre())

    def _qualifier(plan, **k):
        _resoudre()
        raise RuntimeError("arrêt de l'épreuve")

    monkeypatch.setattr(jev, "qualifier", _qualifier)
    job = {"id": 1, "sub": "sub-jev", "org_id": 45, "params": {}, "adresse": "a"}
    assert jev_jobs_worker._tranche(job) == "failed"
    _sans_cle_ni_none(cles_vues, "45")


def test_la_copie_des_images_connues_resout_sous_sa_cle_de_service(cles_vues, monkeypatch):
    from oto_mcp import images_connues_worker as w

    monkeypatch.setattr(w.reg, "reserver", lambda n: [{"empreinte": "a"}, {"empreinte": "b"}])
    monkeypatch.setattr(w, "_traiter", lambda img: (_resoudre(), w.reg.COPIEE)[1])
    assert w._tour() == (2, 2)
    _sans_cle_ni_none(cles_vues, "service:images_connues")


def test_la_cle_d_une_execution_sans_org():
    assert quota_dns.cle(12) == "12"
    assert quota_dns.cle(None, "abc") == "sub:abc"
    assert quota_dns.cle(None, None, service="scheduler") == "service:scheduler"
    assert quota_dns.cle(None) == quota_dns.ANONYME


# ── 2. Le comportement : une org saturée ne bloque pas les autres ─────────────────

@pytest.fixture
def dns_qui_ne_repond_pas(monkeypatch):
    """Les noms en `lent-` ne répondent pas tant que l'épreuve ne les libère pas ; les autres tout de suite.
    En sortie, tout est libéré et la lib a rendu chaque place."""
    libere = threading.Event()

    def getaddrinfo(host, port, *a, **k):
        if host.startswith("lent-"):
            libere.wait(10)
        return _reponse(port)

    monkeypatch.setattr(url_guard.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(egress, "DELAI_RESOLUTION_S", 0.2)
    yield libere
    libere.set()
    fin = time.monotonic() + 5
    while ((url_guard._scope_tokens or url_guard._account_tokens or url_guard._in_flight)
           and time.monotonic() < fin):
        time.sleep(0.01)
    assert not url_guard._scope_tokens and not url_guard._account_tokens and not url_guard._in_flight, \
        "la lib a rendu chaque place"


def _lent(i: int) -> str:
    # Un domaine par nom : le sous-plafond par domaine (8) ne se mêle pas de l'épreuve.
    return f"lent-{i}.d{uuid.uuid4().hex[:12]}.example"


def test_une_org_qui_sature_son_quota_ne_bloque_pas_une_autre(dns_qui_ne_repond_pas):
    """L'org A occupe toutes ses places avec des noms qui ne répondent pas : sa résolution suivante est refusée tout
    de suite, celle de l'org B passe."""
    quota = url_guard.MAX_RESOLUTIONS_PER_SCOPE

    def _sous_a(i):
        with quota_dns.portee(1):
            with pytest.raises(OSError):
                egress.resolved_addresses(_lent(i), 443)

    with ThreadPoolExecutor(max_workers=quota) as pool:
        list(pool.map(_sous_a, range(quota)))
    # Les fils de résolution de A tournent toujours (le délai a rendu la main aux appelants, pas au DNS).
    assert url_guard._scope_tokens.get("1") == quota

    with quota_dns.portee(1):
        debut = time.monotonic()
        with pytest.raises(OSError, match="trop de résolutions"):
            egress.resolved_addresses(_lent(quota), 443)
        assert time.monotonic() - debut < 0.1, "refusé tout de suite, sans attendre le délai"

    with quota_dns.portee(2):
        assert egress.resolved_addresses(_nom(), 443) == {_ADRESSE}


def test_sans_cle_le_quota_d_une_org_ne_s_applique_pas(dns_qui_ne_repond_pas):
    """Le témoin du précédent : la même saturation, sans clé, ne laisse rien à part — c'est la clé qui borne A."""
    assert url_guard.RESOLUTION_SCOPE.get() is None
    with pytest.raises(OSError):
        egress.resolved_addresses(_lent(0), 443)
    assert not url_guard._scope_tokens


def test_le_quota_d_un_compte_vaut_a_travers_ses_orgs(dns_qui_ne_repond_pas):
    """Un même sub occupe le quota de deux de ses orgs : son quota de compte est plein. Sa résolution suivante, dans
    une TROISIÈME org encore vide, est refusée tout de suite ; un autre sub, dans cette même org, passe."""
    par_compte, par_org = url_guard.MAX_RESOLUTIONS_PER_ACCOUNT, url_guard.MAX_RESOLUTIONS_PER_SCOPE
    orgs = -(-par_compte // par_org)
    assert orgs >= 2, "l'épreuve suppose un compte qui dépasse le quota d'une seule org"

    def _sous_a(i):
        with quota_dns.portee(100 + i % orgs, "sub-a"):
            with pytest.raises(OSError):
                egress.resolved_addresses(_lent(i), 443)

    with ThreadPoolExecutor(max_workers=par_compte) as pool:
        list(pool.map(_sous_a, range(par_compte)))
    assert url_guard._account_tokens.get("sub-a") == par_compte
    assert all(url_guard._scope_tokens.get(str(100 + o), 0) <= par_org for o in range(orgs))
    assert url_guard._scope_tokens.get("200") is None, "la troisième org n'a encore rien pris"

    with quota_dns.portee(200, "sub-a"):
        debut = time.monotonic()
        with pytest.raises(OSError, match="trop de résolutions"):
            egress.resolved_addresses(_lent(par_compte), 443)
        assert time.monotonic() - debut < 0.1, "refusé tout de suite, sans attendre le délai"

    with quota_dns.portee(200, "sub-b"):
        assert egress.resolved_addresses(_nom(), 443) == {_ADRESSE}


# ── 3. #2247 : la résolution du transport épinglé est bornée ─────────────────────

def test_resolved_addresses_passe_par_resolve_bounded(monkeypatch):
    """`egress.resolved_addresses` lit la façade publique de la lib (`url_guard.resolve_bounded`), jamais
    `_resolve_within` ; elle garde les adresses des paires (famille, adresse) et traduit un plafond en `OSError`."""
    appels: list = []

    def _bornee(host, port, seconds):
        appels.append((host, port, seconds))
        return [(socket.AF_INET, _ADRESSE), (socket.AF_INET6, "2001:db8::1")]

    def _privee(*a, **k):
        raise AssertionError("`_resolve_within` est privée : la façade est `resolve_bounded`")

    monkeypatch.setattr(url_guard, "resolve_bounded", _bornee)
    monkeypatch.setattr(url_guard, "_resolve_within", _privee)
    assert egress.resolved_addresses("hote.example", 8443) == {_ADRESSE, "2001:db8::1"}
    assert appels == [("hote.example", 8443, egress.DELAI_RESOLUTION_S)]

    def _plein(host, port, seconds):
        raise url_guard.PinRefused("plein")

    monkeypatch.setattr(url_guard, "resolve_bounded", _plein)
    with pytest.raises(OSError, match="trop de résolutions"):
        egress.resolved_addresses("hote.example", 443)


def test_une_resolution_qui_ne_repond_pas_rend_le_fil_vite(dns_qui_ne_repond_pas):
    """`egress.resolved_addresses` (la résolution du transport épinglé et du refus précoce) : un nom qui ne répond
    pas lève `TimeoutError` au délai, le fil de l'appelant est rendu, la résolution continue à part."""
    debut = time.monotonic()
    with quota_dns.portee(3), pytest.raises(TimeoutError):
        egress.resolved_addresses(_lent(0), 443)
    assert time.monotonic() - debut < 1.0
    assert url_guard._scope_tokens.get("3") == 1, "la résolution occupe encore sa place, sous la clé de l'org"


def test_le_transport_epingle_rend_un_delai_de_connexion(dns_qui_ne_repond_pas, monkeypatch):
    """Sur une session gardée, un nom qui ne répond pas finit en délai de connexion, vite, sans socket ouverte."""
    import requests

    from oto_mcp import egress_transport

    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://instance.example")
    ouvertes: list = []
    monkeypatch.setattr(egress_transport, "_ouvrir", lambda *a, **k: ouvertes.append(a))
    s = egress_transport.session(connector="t", titulaire=egress.AGENT)
    debut = time.monotonic()
    with quota_dns.portee(3), pytest.raises(requests.exceptions.ConnectTimeout):
        s.get(f"https://{_lent(0)}/", timeout=30)
    assert time.monotonic() - debut < 2.0
    assert ouvertes == []
