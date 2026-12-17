"""`data_create_datastore` crée au nom d'un PROPRIÉTAIRE, range dans un PROJET, et en LOT.

Avant : un tableau d'org rangé dans un projet coûtait trois appels (créer — il naît
personnel —, transférer à l'org, lier au projet), et le transfert, réservé à une
session, refusait tout le chemin à un jeton. Ces bancs tiennent le geste en UN appel,
sur la base réelle, par le tool MONTÉ :

- `owner` passe par la garde de la route REST (`proprietaire_demande`), mêmes codes ;
- `project_id` est jugé AVANT la première création (projet, contexte d'org, écriture,
  portée) — un refus ne laisse aucun tableau derrière lui ;
- le lien passe par le vrai `oto_project op=link` : il se lit dans `project_links` ;
- un lot rend un résultat par tableau, un échec n'arrête pas les autres ;
- sans les paramètres neufs, la réponse d'un tableau seul ne bouge pas.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from oto_mcp.mcp_errors import McpError


@pytest.fixture(scope="module")
def monde(live):
    """Moi, membre simple des orgs A et B et d'une équipe de A ; un tiers seul dans V.
    Un projet d'org dans A, un dans B, un dans V ; un projet personnel d'un autre membre
    de A, partagé à moi en LECTURE."""
    from oto_mcp import db, group_store, org_store

    u = uuid.uuid4().hex[:8]
    moi, tiers, autre = f"moi_{u}", f"tiers_{u}", f"autre_{u}"
    for s in (moi, tiers, autre):
        db.upsert_user(s, email=f"{s}@example.test")
    org_a = org_store.create_org(f"a_{u}", created_by=tiers)
    org_b = org_store.create_org(f"b_{u}", created_by=tiers)
    org_v = org_store.create_org(f"v_{u}", created_by=tiers)
    for o in (org_a, org_b):
        org_store.add_org_member(o, moi)
    org_store.add_org_member(org_a, autre)
    org_store.add_org_member(org_v, tiers)
    org_store.set_active_org(moi, org_a)
    eq_a = group_store.create_group(org_a, f"eq_a_{u}", created_by=tiers)
    group_store.add_group_member(eq_a, moi)
    eq_v = group_store.create_group(org_v, f"eq_v_{u}", created_by=tiers)
    m = {"moi": moi, "org_a": org_a, "org_b": org_b, "org_v": org_v,
         "eq_a": eq_a, "eq_v": eq_v}
    m["projet_a"] = db.create_project("org", str(org_a), f"pa_{u}", created_by=moi)
    m["projet_b"] = db.create_project("org", str(org_b), f"pb_{u}", created_by=moi)
    m["projet_v"] = db.create_project("org", str(org_v), f"pv_{u}", created_by=tiers)
    m["projet_lu"] = db.create_project("user", autre, f"pl_{u}", created_by=autre,
                                       context_org_id=org_a)
    db.grant_resource("project", str(m["projet_lu"]), "user", moi, role="viewer")
    return m


@pytest.fixture
def outil(monde, monkeypatch):
    """Le tool MONTÉ, appelé par moi, depuis la face agent."""
    from fastmcp import FastMCP

    from oto_mcp import access, session_org
    from oto_mcp.tools import datastore as surface

    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: monde["moi"])
    face = session_org.set_call_face(session_org.FACE_MCP)
    mcp = FastMCP("creation-lot")
    surface.register(mcp)
    yield asyncio.run(mcp.get_tool("data_create_datastore")).fn
    session_org.reset_call_face(face)


@pytest.fixture
def appel_dans(monde):
    """Pose l'org de l'appel (`_org=`) le temps d'un banc."""
    from oto_mcp import session_org
    jetons = []

    def poser(org_id):
        jetons.append(session_org.set_call_org(org_id))
    yield poser
    for j in reversed(jetons):
        session_org.reset_call_org(j)


def _nom(prefixe="t") -> str:
    return f"{prefixe}-{uuid.uuid4().hex[:8]}"


def _proprietaire(ns_id: int) -> tuple[str, str]:
    from oto_mcp import db
    n = db.get_datastore_by_id(int(ns_id))
    return n["owner_type"], str(n["owner_id"])


def _nb_tableaux() -> int:
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute("SELECT count(*) AS n FROM user_datastores").fetchone()["n"]


def _lies(project_id: int) -> set[int]:
    from oto_mcp import db
    return {int(l["datastore_id"]) for l in db.list_project_links(project_id)
            if l["target_type"] == "tableau" and l.get("datastore_id") is not None}


def _code(e: pytest.ExceptionInfo) -> str:
    return (e.value.error.data or {}).get("code")


# ── owner ─────────────────────────────────────────────────────────────────────

def test_un_membre_cree_un_tableau_de_son_org(outil, monde):
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]})
    assert (out["owner_type"], out["owner_id"]) == ("org", str(monde["org_a"]))
    assert out["is_personal"] is False and "avertissement" not in out
    assert _proprietaire(out["ns_id"]) == ("org", str(monde["org_a"]))


def test_un_non_membre_est_refuse_not_org_member_et_rien_n_est_cree(outil, monde):
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner={"type": "org", "id": monde["org_v"]})
    assert _code(e) == "not_org_member"
    assert _nb_tableaux() == avant


def test_une_equipe_dont_je_suis_membre(outil, monde):
    out = outil(datastore=_nom(), owner={"type": "group", "id": monde["eq_a"]})
    assert _proprietaire(out["ns_id"]) == ("group", str(monde["eq_a"]))


def test_une_equipe_dont_je_ne_suis_pas_est_refusee_not_group_member(outil, monde):
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner={"type": "group", "id": monde["eq_v"]})
    assert _code(e) == "not_group_member"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("owner,code", [
    ({"type": "org", "id": "pas-un-id"}, "invalid_owner_id"),
    ({"type": "martien", "id": 1}, "invalid_owner_type")])
def test_un_owner_mal_forme_porte_le_code_de_la_route(outil, owner, code):
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner=owner)
    assert _code(e) == code


def test_l_org_de_l_appel_ne_decide_pas_du_proprietaire(outil, monde, appel_dans):
    """ADR 0068 : `_org=` ne pose pas le propriétaire, même avec `project_id`."""
    appel_dans(monde["org_a"])
    out = outil(datastore=_nom(), project_id=monde["projet_a"])
    assert (out["owner_type"], out["owner_id"]) == ("user", monde["moi"])
    assert out["link_status"] == "linked"
    assert out["ns_id"] in _lies(monde["projet_a"])


# ── project_id ────────────────────────────────────────────────────────────────

def test_un_tableau_personnel_sans_org_d_appel_se_range_dans_le_projet_de_l_org_active(
        outil, monde):
    """Sans `_org=`, la portée jugée d'entrée lit la même org que celle que la création
    inscrit sur le tableau (`context_org_id`) : l'org active. Sinon le refus d'entrée
    contredirait le lien qui, lui, passerait."""
    out = outil(datastore=_nom(), project_id=monde["projet_a"])
    assert (out["owner_type"], out["link_status"]) == ("user", "linked")
    assert out["ns_id"] in _lies(monde["projet_a"])


def test_project_id_range_le_tableau_dans_le_projet(outil, monde):
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
                project_id=monde["projet_a"])
    assert out["link_status"] == "linked" and out["project_id"] == monde["projet_a"]
    assert out["ns_id"] in _lies(monde["projet_a"])


def test_un_projet_seulement_lu_est_refuse_avant_toute_creation(outil, monde):
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
              project_id=monde["projet_lu"])
    assert _code(e) == "forbidden"
    assert _nb_tableaux() == avant


def test_un_projet_d_une_autre_org_que_l_appel_est_refuse_avant(outil, monde, appel_dans):
    appel_dans(monde["org_a"])
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
              project_id=monde["projet_b"])
    assert _code(e) == "wrong_org_context"
    assert _nb_tableaux() == avant


def test_un_owner_d_une_autre_org_que_le_projet_est_refuse_avant(outil, monde, appel_dans):
    """Le tableau d'A ne se range pas dans un projet de B : son lien serait refusé
    (`target_out_of_scope`) après sa création. Refusé d'entrée, rien n'est créé."""
    appel_dans(monde["org_b"])
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
              project_id=monde["projet_b"])
    assert _code(e) == "owner_not_in_project_org"
    assert _nb_tableaux() == avant


def test_une_equipe_de_l_org_du_projet_s_y_range(outil, monde):
    out = outil(datastore=_nom(), owner={"type": "group", "id": monde["eq_a"]},
                project_id=monde["projet_a"])
    assert out["link_status"] == "linked" and out["ns_id"] in _lies(monde["projet_a"])


def test_un_projet_inconnu_est_refuse_avant(outil):
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastore=_nom(), project_id=2_000_000_000)
    assert _code(e) == "unknown_project"
    assert _nb_tableaux() == avant


# ── le lot ────────────────────────────────────────────────────────────────────

def test_un_lot_mixte_rend_un_resultat_par_tableau(outil, monde):
    """Un nom déjà pris n'arrête pas les autres : ils sont créés ET rangés."""
    pris = _nom("pris")
    outil(datastore=pris, owner={"type": "org", "id": monde["org_a"]})
    noms = [_nom("x1"), pris, _nom("x2")]
    recu = outil(datastores=[{"datastore": n} for n in noms],
                 owner={"type": "org", "id": monde["org_a"]}, project_id=monde["projet_a"])
    assert (recu["created"], recu["linked"], recu["failed"]) == (2, 2, 1)
    par_nom = {r["datastore"]: r for r in recu["results"]}
    assert par_nom[pris]["ok"] is False and par_nom[pris]["code"] == "datastore_exists"
    assert par_nom[pris]["link_status"] == "skipped" and "ns_id" not in par_nom[pris]
    lies = _lies(monde["projet_a"])
    for n in (noms[0], noms[2]):
        r = par_nom[n]
        assert r["ok"] is True and r["link_status"] == "linked" and r["ns_id"] in lies
        assert (r["owner_type"], r["owner_id"]) == ("org", str(monde["org_a"]))


def test_un_lot_porte_le_schema_de_chaque_tableau(outil, monde):
    sch = {"fields": [{"key": "siren", "type": "text"}], "key": "siren"}
    recu = outil(datastores=[{"datastore": _nom(), "schema": sch},
                             {"datastore": _nom(), "schema": {"fields": [{"key": 1}]}}],
                 owner={"type": "org", "id": monde["org_a"]})
    bon, mauvais = recu["results"]
    assert bon["ok"] is True and _schema(bon["ns_id"])["key"] == "siren"
    assert mauvais["ok"] is False and mauvais["code"] == "invalid_schema"


def _schema(ns_id):
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute("SELECT schema FROM user_datastores WHERE id = %s",
                         (ns_id,)).fetchone()["schema"]


def test_un_doublon_dans_le_lot_est_refuse_d_entree(outil, monde):
    avant = _nb_tableaux()
    n = _nom()
    with pytest.raises(McpError) as e:
        outil(datastores=[{"datastore": _nom()}, {"datastore": n}, {"datastore": n}],
              owner={"type": "org", "id": monde["org_a"]})
    assert _code(e) == "duplicate_in_batch"
    assert _nb_tableaux() == avant


def test_un_lot_au_dela_du_plafond_est_refuse_d_entree(outil):
    from oto_mcp.datastore.registre import MAX_LOT_DE_CREATION
    avant = _nb_tableaux()
    with pytest.raises(McpError) as e:
        outil(datastores=[{"datastore": f"t{i}"} for i in range(MAX_LOT_DE_CREATION + 1)])
    assert _code(e) == "batch_too_large"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("kwargs", [
    {}, {"datastore": "a", "datastores": [{"datastore": "b"}]},
    {"datastores": [{"datastore": "b"}], "schema": {"fields": []}},
    {"datastores": [{"name": "b"}]}])
def test_les_formes_ambigues_sont_refusees(outil, kwargs):
    with pytest.raises(McpError):
        outil(**kwargs)


def test_un_lot_personnel_sous_une_org_demandee_avertit_une_fois(outil, monde,
                                                                appel_dans):
    appel_dans(monde["org_a"])
    recu = outil(datastores=[{"datastore": _nom()}, {"datastore": _nom()}])
    assert "owner=" in recu["avertissement"] and "oto_resource" in recu["avertissement"]
    assert all("avertissement" not in r for r in recu["results"])


# ── la réponse d'un tableau seul ne bouge pas ─────────────────────────────────

def test_sans_parametre_neuf_la_reponse_est_celle_du_store(outil, monde):
    """Le copilote lit `ns_id` au premier niveau pour offrir son annulation."""
    out = outil(datastore=_nom())
    assert isinstance(out["ns_id"], int)
    assert {"results", "link_status", "project_id", "created"}.isdisjoint(out)
    assert set(out) == {"id", "ns_id", "datastore", "url", "owner_type", "owner_id",
                        "is_personal"}


# ── jeton : la même règle que la route REST ───────────────────────────────────

def test_sous_un_jeton_la_creation_au_nom_de_l_org_passe_comme_en_rest(outil, monde):
    """`POST /api/datastores` ouvre `owner` à un jeton `oto_` non porté (aucune garde
    de session) : la face agent fait de même — et ne devient pas pour autant un
    contournement du TRANSFERT, qui reste réservé à une session sur les deux faces."""
    from oto_mcp.auth import token_scopes
    from oto_mcp.capabilities._session_exigee import porteur_de_jeton
    from oto_mcp.capabilities.registry import CAPABILITIES

    route = next(c for c in CAPABILITIES if c.key == "me.datastore.create_datastore")
    assert route.rest.allow_api_token is True

    token_scopes.set_current(None, token_id=987654)
    try:
        assert porteur_de_jeton()
        out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
                    project_id=monde["projet_a"])
        assert out["owner_type"] == "org" and out["link_status"] == "linked"
    finally:
        token_scopes.set_current(None, token_id=None)


def test_une_naissance_chez_l_org_est_observee(outil, monde, monkeypatch):
    """ADR 0068 §4 : le pendant d'`oto_project op=create owner_type=org`."""
    from oto_mcp.capabilities.datastore import creation

    vus = []
    monkeypatch.setattr(creation._portee, "observer",
                        lambda ctx, **kw: vus.append((ctx.channel, kw["vers"],
                                                      kw["ressource_id"])))
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]})
    assert vus == [("mcp", "org", out["ns_id"])]
    outil(datastore=_nom())
    assert len(vus) == 1, "un tableau personnel n'élargit rien"


# ── une panne imprévue ne cache pas ce qui a été créé ─────────────────────────

def test_une_panne_du_lien_d_un_tableau_seul_dit_qu_il_existe(outil, monde, monkeypatch):
    from oto_mcp.capabilities.datastore import creation

    def panne(*a, **k):
        raise RuntimeError("base perdue")
    monkeypatch.setattr(creation, "lier", panne)
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
                project_id=monde["projet_a"])
    assert isinstance(out["ns_id"], int) and out["link_status"] == "failed"
    assert out["link_error"]["code"] == "internal_error"
    assert str(out["ns_id"]) in out["link_error"]["message"]


def test_une_panne_arrete_le_lot_et_le_recu_le_dit(outil, monde, monkeypatch):
    from oto_mcp.capabilities.datastore import creation

    vrai, appels = creation.creer, []

    def creer(*a, **k):
        appels.append(1)
        if len(appels) == 2:
            raise RuntimeError("base perdue")
        return vrai(*a, **k)
    monkeypatch.setattr(creation, "creer", creer)
    recu = outil(datastores=[{"datastore": _nom()} for _ in range(4)],
                 owner={"type": "org", "id": monde["org_a"]})
    codes = [r.get("code") for r in recu["results"]]
    assert codes == [None, "internal_error", "not_attempted", "not_attempted"]
    assert recu["aborted"]["at"] == 1 and recu["created"] == 1 and recu["failed"] == 3


# ── la liste d'outils d'un travail hébergé, et son verrou d'org ───────────────

def _nb_par_noms(noms) -> int:
    """Les tableaux de CES noms — pas un `count(*)` global, que des voisins (`-n 2`)
    font bouger."""
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute("SELECT count(*) AS n FROM user_datastores WHERE namespace = ANY(%s)",
                         (list(noms),)).fetchone()["n"]


@pytest.fixture
def travail(monde):
    """Pose, le temps d'un banc, le verrou d'un jeton de délégation : moi, un travail
    de l'org A dont la charge EN BASE liste `outils`."""
    from oto_mcp import db, verrou_org
    from oto_mcp.verrou_org import Verrou
    poses = []

    def poser(outils, org=None):
        org = monde["org_a"] if org is None else org
        job = db.enqueue_job(org, "start", payload={"tools": list(outils)}, sub=monde["moi"])
        poses.append(verrou_org.poser(Verrou(sub=monde["moi"], org_id=org,
                                             job_id=int(job["id"]))))
    yield poser
    for p in reversed(poses):
        verrou_org.lever(p)


def test_un_travail_sans_oto_project_ne_range_pas_et_rien_n_est_cree(outil, monde, travail):
    """Le lien passe par `oto_project op=link`, appelé DANS le serveur : la liste du
    travail, tenue par le middleware pour l'outil APPELÉ seulement, est rejouée ici —
    avant toute création, en mode seul comme en lot."""
    travail(["data_create_datastore"])
    seul, lot = _nom(), [_nom(), _nom()]
    with pytest.raises(McpError) as e:
        outil(datastore=seul, owner={"type": "org", "id": monde["org_a"]},
              project_id=monde["projet_a"])
    assert _code(e) == "tool_not_in_job" and e.value.error.data["tool"] == "oto_project"
    with pytest.raises(McpError) as e:
        outil(datastores=[{"datastore": n} for n in lot],
              owner={"type": "org", "id": monde["org_a"]}, project_id=monde["projet_a"])
    assert _code(e) == "tool_not_in_job"
    assert _nb_par_noms([seul, *lot]) == 0
    # Sans `project_id`, le même travail crée — le refus ne vise que le lien.
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]})
    assert out["owner_type"] == "org"


def test_un_travail_qui_liste_oto_project_range(outil, monde, travail):
    travail(["data_create_datastore", "oto_project"])
    out = outil(datastore=_nom(), owner={"type": "org", "id": monde["org_a"]},
                project_id=monde["projet_a"])
    assert out["link_status"] == "linked" and out["ns_id"] in _lies(monde["projet_a"])


def test_un_travail_de_l_org_a_ne_cree_pas_chez_l_org_b(outil, monde, travail):
    """Membre de A et de B, mais le travail est de A : `owner` = B (ou une équipe de B)
    est refusé par le verrou d'org (`roles`, mode `enforce`, le défaut) — la route REST
    refuse, elle, tout jeton de délégation (`api.base.ROUTES_DE_LA_DELEGATION`)."""
    from oto_mcp import group_store
    eq_b = group_store.create_group(monde["org_b"], f"eq_b_{uuid.uuid4().hex[:6]}",
                                    created_by=monde["moi"])
    group_store.add_group_member(eq_b, monde["moi"])
    travail(["data_create_datastore", "oto_project"])
    noms = [_nom(), _nom()]
    with pytest.raises(McpError) as e:
        outil(datastore=noms[0], owner={"type": "org", "id": monde["org_b"]})
    assert _code(e) == "not_org_member"
    with pytest.raises(McpError) as e:
        outil(datastore=noms[1], owner={"type": "group", "id": eq_b})
    assert _code(e) == "not_group_member"
    assert _nb_par_noms(noms) == 0


def test_un_jeton_porte_n_atteint_pas_la_creation():
    """Un jeton PORTÉ n'entre pas sur la face MCP (`server._verify_api_token`, banc
    `tests/test_mcp_api_token.py`) ; sur la face REST, sa portée ne couvre pas la
    création — `project_id` ou pas, rien à garder de plus dans le tool."""
    from oto_mcp.auth import token_scopes
    portee = {"namespaces": {"1": "write"}, "projects": {"1": "read"}}
    assert not token_scopes.authorize(portee, "POST", "/api/datastores")
    assert not token_scopes.authorize(portee, "POST", "/api/me/projects")


# ── un lot refusé d'entrée ne laisse AUCUN tableau ─────────────────────────────

@pytest.mark.parametrize("cas", ["inconnu", "lu", "autre_org_appel", "portee",
                                 "non_membre", "equipe_etrangere"])
def test_un_lot_refuse_d_entree_ne_cree_rien(outil, monde, appel_dans, cas):
    owner = {"type": "org", "id": monde["org_a"]}
    projet = monde["projet_a"]
    if cas == "inconnu":
        projet = 2_000_000_000
    elif cas == "lu":
        projet = monde["projet_lu"]
    elif cas == "autre_org_appel":
        appel_dans(monde["org_a"])
        projet = monde["projet_b"]
    elif cas == "portee":
        appel_dans(monde["org_b"])
        projet = monde["projet_b"]
    elif cas == "non_membre":
        owner = {"type": "org", "id": monde["org_v"]}
    else:
        owner = {"type": "group", "id": monde["eq_v"]}
    noms = [_nom(), _nom(), _nom()]
    with pytest.raises(McpError) as e:
        outil(datastores=[{"datastore": n} for n in noms], owner=owner, project_id=projet)
    assert _code(e) in {"unknown_project", "forbidden", "wrong_org_context",
                        "owner_not_in_project_org", "not_org_member", "not_group_member"}
    assert _nb_par_noms(noms) == 0


# ── la copie Python de la portée = le SQL du lien ─────────────────────────────

def test_la_portee_d_un_tableau_neuf_est_celle_du_sql(monde, appel_dans, live):
    """`portee_admet_un_tableau_neuf` recopie `_portee_sql('tableau')` pour un tableau qui
    n'existe pas encore. Chaque paire (projet, propriétaire) est jugée par les deux : la
    copie AVANT la création, le SQL sur le tableau réellement créé."""
    from oto_mcp import db
    from oto_mcp.db import projects as dbp

    perso_a = db.create_project("user", monde["moi"], _nom("pp"), created_by=monde["moi"],
                                context_org_id=monde["org_a"])
    perso_nu = db.create_project("user", monde["moi"], _nom("pn"), created_by=monde["moi"])
    equipe = db.create_project("group", str(monde["eq_a"]), _nom("pe"),
                               created_by=monde["moi"])
    projets = [monde["projet_a"], monde["projet_b"], perso_a, perso_nu, equipe]
    proprios = [("org", str(monde["org_a"]), None), ("org", str(monde["org_b"]), None),
                ("group", str(monde["eq_a"]), None), ("group", str(monde["eq_v"]), None),
                ("user", monde["moi"], monde["org_a"]), ("user", monde["moi"], monde["org_b"]),
                ("user", monde["moi"], None)]
    vus = set()
    for ot, oid, org_appel in proprios:
        ns = db.create_datastore(ot, oid, _nom("par"), context_org_id=org_appel)
        for p in projets:
            copie = dbp.portee_admet_un_tableau_neuf(p, ot, oid, context_org_id=org_appel)
            sql = ns in dbp.refs_dans_la_portee(p, "tableau", [ns])
            assert copie == sql, (p, ot, oid, org_appel)
            vus.add(copie)
    assert vus == {True, False}


# ── hors de la boucle, et l'annulation du copilote ────────────────────────────

def test_le_tool_est_synchrone_donc_servi_au_fil(monde):
    """~34 requêtes par tableau rangé : le corps doit tourner HORS de la boucle. Un tool
    `def` est servi au fil par FastMCP (`run_in_thread`, défaut) ; un `async def` le
    tiendrait dans la boucle mono-loop."""
    import inspect
    from fastmcp import FastMCP
    from oto_mcp.tools import datastore as surface
    mcp = FastMCP("creation-fil")
    surface.register(mcp)
    t = asyncio.run(mcp.get_tool("data_create_datastore"))
    assert not inspect.iscoroutinefunction(t.fn) and t.run_in_thread is True


def test_l_annulation_d_un_tableau_d_org_suit_le_droit_de_le_supprimer(monde, live):
    from oto_mcp import db, org_store
    from oto_mcp.capabilities.copilot import annulation

    assert not annulation.annulable("data_create_datastore",
                                    {"datastores": [{"datastore": "x"}]})
    assert annulation.annulable("data_create_datastore", {"datastore": "x"})

    ns = db.create_datastore("org", str(monde["org_a"]), _nom("an"))
    rendu = {"ns_id": ns, "owner_type": "org", "owner_id": str(monde["org_a"])}
    prep = annulation.Preparation("data_create_datastore", "g", extra={"sub": monde["moi"]})
    assert annulation.offre(prep, rendu) is None, "un membre simple ne le supprimerait pas"
    org_store.add_org_member(monde["org_a"], monde["moi"], "org_admin")
    try:
        assert annulation.offre(prep, rendu) == ("table", {"ns_id": ns})
    finally:
        org_store.add_org_member(monde["org_a"], monde["moi"], "org_member")
    perso = {"ns_id": ns, "owner_type": "user", "owner_id": monde["moi"]}
    assert annulation.offre(prep, perso) == ("table", {"ns_id": ns})


def test_le_copilote_demande_toujours_pour_l_org_et_le_lot():
    """« Ne plus demander », donné pour un tableau privé, ne couvre ni un tableau ouvert
    à toute l'org ou une équipe, ni un lot sans annulation."""
    from oto_mcp.capabilities.copilot import classement as c
    assert c.classer("data_create_datastore", {"datastore": "x"}) == c.ECRITURE
    for args in ({"datastore": "x", "owner": {"type": "org", "id": 1}},
                 {"datastore": "x", "owner": {"type": "group", "id": 1}},
                 {"datastores": [{"datastore": "x"}]}):
        assert c.classer("data_create_datastore", args) == c.DESTRUCTIF
        assert not c.rouge("data_create_datastore", args)
