"""L'accord explicite du lecteur, EXIGÉ par le serveur (`apps_appel.exiger_confirmation`),
contre un PostgreSQL réel, sans double des capacités de lignes.

Le monde : l'auteur a le tableau ; un éditeur E de l'app ne l'a pas ; le lecteur a Use
sur l'app et écrit le tableau ; B, éditeur de l'app, a aussi le tableau. Après une
écriture de E, la version servie est écrite par un autre que son auteur
(`accord_exige`) : son code s'exécute avec les droits auteur ∩ lecteur, que E n'a pas.
Le clic dans l'app ne vaut plus accord, et le serveur ne s'en remet pas à l'hôte : sans
`confirmed: true`, le geste est refusé, AVANT de brûler le jeton."""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from _apps_standard import conforme

HOTE = "https://manage.oto.cx"   # une origine que le banc déclare (`conftest.ORIGINES_CORS`)
SCHEMA = {"fields": [{"key": "name", "type": "text"}, {"key": "status", "type": "text"}]}


@pytest.fixture
def monde(live, monkeypatch):
    from oto_mcp import db, org_store
    from oto_mcp.capabilities import resources as R
    from oto_mcp.datastore.core import make_store
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    monkeypatch.setattr(R.email._gabarits, "send_app_edited_email", lambda to, **kw: True)
    u = uuid.uuid4().hex[:8]
    auteur, editeur, lecteur, plein = (f"{p}_{u}" for p in
                                       ("auteur", "editeur", "lecteur", "plein"))
    for s in (auteur, editeur, lecteur, plein):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    ns_id = db.create_datastore("user", auteur, f"leads_{u}", context_org_id=org)
    st = make_store(auteur)
    st.set_schema(str(ns_id), SCHEMA)
    st.append_row(str(ns_id), {"name": "Acme", "status": "open"})
    manifest = conforme({"tables": {"leads": {"table": str(ns_id), "fields": ["name", "status"],
                                              "add": ["name", "status"]}}})
    app = db.apps.create(("user", auteur), org, title=f"Desk {u}", manifest=manifest,
                         html="<p>v1</p>", thumbnail=None, by=auteur)
    rid = str(app["id"])
    for sub, role in ((editeur, "editor"), (plein, "editor"), (lecteur, "contributor")):
        db.grant_resource("app", rid, "user", sub, role=role, granted_by=auteur)
    # Qui clique écrit par l'app : le rôle `member` du manifeste au standard.
    db.apps.set_app_role(rid, "user", lecteur, "member")
    for sub in (lecteur, plein):
        db.grant_resource("datastore_namespace", str(ns_id), "user", sub, role="editor",
                          granted_by=auteur)
    return {"auteur": auteur, "editeur": editeur, "lecteur": lecteur, "plein": plein,
            "org": org, "ns_id": ns_id, "app": int(app["id"])}


@contextmanager
def _ecran(sub):
    """Ce que l'adaptateur REST pose pour l'écran hôte : session interactive, origine
    déclarée."""
    from oto_mcp import client_trace, geste
    jeton = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        client_trace.reset(jeton)


def _ctx(m, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    return ResolvedCtx(sub=sub, org_id=m["org"], channel="rest")


def _app(m, sub, **kw):
    from oto_mcp.capabilities import apps as A
    return A._app(_ctx(m, sub), A.AppInput(app_id=m["app"], **kw))


def _ligne(m):
    from oto_mcp import db
    return db.apps.get(m["app"])


def _ajouter(nom):
    return dict(action="add_row", table="leads", values={"name": nom, "status": "won"})


def _accord(m, **corps):
    from oto_mcp.capabilities import apps_appel as C
    return C._consent(_ctx(m, m["lecteur"]), C.AppCallInput(app_id=m["app"], **corps))


def _appel(m, **corps):
    from oto_mcp.capabilities import apps_appel as C
    return C._call(_ctx(m, m["lecteur"]), C.AppCallInput(app_id=m["app"], **corps))


def _noms(m):
    from oto_mcp.datastore.core import make_store
    return sorted(r["name"] for r in make_store(m["auteur"]).list_rows(str(m["ns_id"])))


def test_ecrite_par_son_auteur_l_app_est_servie_sans_confirmed(monde):
    m = monde
    with _ecran(m["lecteur"]):
        accord = _accord(m, **_ajouter("Beta"))
        assert accord["confirm"] is False
        out = _appel(m, consent=accord["consent"], **_ajouter("Beta"))
    assert out["row"]["name"] == "Beta"


def test_ecrite_par_un_editeur_sans_les_tableaux_le_geste_exige_confirmed(monde):
    from oto_mcp.capabilities._types import AuthzDenied
    m = monde
    _app(m, m["editeur"], op="patch", edits=[{"find": "v1", "replace": "v2"}])
    with _ecran(m["lecteur"]):
        accord = _accord(m, **_ajouter("Gamma"))
        assert accord["confirm"] is True
        # Le jeton seul ne suffit pas : refusé, et le jeton n'est pas brûlé.
        with pytest.raises(AuthzDenied) as e:
            _appel(m, consent=accord["consent"], **_ajouter("Gamma"))
        assert (e.value.status, e.value.code) == (403, "confirmation_required")
        assert _noms(m) == ["Acme"]
        # L'hôte a affiché le résumé, le lecteur a confirmé : le MÊME jeton sert.
        out = _appel(m, consent=accord["consent"], confirmed=True, **_ajouter("Gamma"))
    assert out["row"]["name"] == "Gamma"
    assert _noms(m) == ["Acme", "Gamma"]


def test_une_app_reecrite_apres_le_jeton_l_exige_aussi(monde):
    """Le jeton émis quand l'app était à son auteur (`confirm: false`) ne sert plus sans
    `confirmed` si un éditeur la réécrit avant qu'il soit utilisé."""
    from oto_mcp.capabilities._types import AuthzDenied
    m = monde
    with _ecran(m["lecteur"]):
        accord = _accord(m, **_ajouter("Delta"))
        assert accord["confirm"] is False
    _app(m, m["editeur"], op="patch", edits=[{"find": "v1", "replace": "v2"}])
    with _ecran(m["lecteur"]):
        with pytest.raises(AuthzDenied) as e:
            _appel(m, consent=accord["consent"], **_ajouter("Delta"))
    assert e.value.code == "confirmation_required"
    assert _noms(m) == ["Acme"]


def test_confirmed_n_entre_pas_dans_l_empreinte(monde):
    """L'hôte demande le jeton avec le corps de l'app, puis appelle avec `confirmed` :
    l'empreinte est la même des deux côtés."""
    from oto_mcp.capabilities import apps_appel as C
    corps = _ajouter("x")
    assert C._empreinte(C.AppCallInput(app_id=1, **corps)) == C._empreinte(
        C.AppCallInput(app_id=1, confirmed=True, **corps))


def test_un_editeur_complet_qui_renomme_ne_reprend_pas_le_code(monde):
    """E écrit le HTML ; B, qui a le tableau, ne change que le titre : il devient l'auteur,
    mais `edited_by` garde E, qui a écrit le code servi — l'accord reste exigé."""
    from oto_mcp.capabilities import apps_appel as C
    m = monde
    _app(m, m["editeur"], op="patch", edits=[{"find": "v1", "replace": "v2"}])
    _app(m, m["plein"], op="update", title="Renommée")
    app = _ligne(m)
    assert (app["title"], app["html"]) == ("Renommée", "<p>v2</p>")
    assert (app["updated_by"], app["edited_by"]) == (m["plein"], m["editeur"])
    assert C.accord_exige(app) is True
    # B réécrit le code : il le reprend à son nom.
    _app(m, m["plein"], op="patch", edits=[{"find": "v2", "replace": "v3"}])
    app = _ligne(m)
    assert (app["updated_by"], app["edited_by"]) == (m["plein"], m["plein"])
    assert C.accord_exige(app) is False
