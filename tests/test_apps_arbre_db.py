"""Une app en plusieurs fichiers, sur une vraie base, par la capacité `oto_apps` : le
découpage qui ne change pas un octet servi, les gestes sur les fichiers, le patch avec
et sans `path`, les révisions qui ne stockent que ce qui change, le budget qui compte
les octets réellement gardés, le brouillon, la restauration, les bornes — et une app à
sections découpée qui retire, rôle par rôle, exactement ce que retire sa jumelle d'un
seul fichier."""
from __future__ import annotations

import hashlib
import uuid

import pytest

from oto_mcp import db
from oto_mcp.capabilities import apps as A
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

MOI = "sub-apps-arbre"
CTX = ResolvedCtx(sub=MOI, org_id=None)

HTML = "\n".join([
    "<!doctype html><html><head>",
    "<style>",
    ".seo { color: red; }",
    "</style>",
    "<script>",
    "(function () { // SEO",
    "  seo(); shared();",
    "})();",
    "(function () { // X",
    "  x(); shared();",
    "})();",
    "</script>",
    "</head><body><div id=\"app\"></div></body></html>",
])
PARTS = [{"path": "head.html", "from_line": 1}, {"path": "styles/seo.css", "from_line": 2},
         {"path": "main.html", "from_line": 5}, {"path": "tabs/seo.js", "from_line": 6},
         {"path": "tabs/x.js", "from_line": 9}, {"path": "foot.html", "from_line": 12}]


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@pytest.fixture(scope="module")
def projet(live):
    return int(db.create_project("user", MOI, "Arbre", created_by=MOI))


@pytest.fixture
def app_id(projet):
    app = db.apps.create(("user", MOI), None, project_id=projet, title="Arbre",
                         manifest={}, html=HTML, thumbnail=None, by=MOI)
    return int(app["id"])


def _app(app_id, **kw):
    return A._app(CTX, A.AppInput(app_id=app_id, **kw))


def _compte(table: str, app_id: int) -> int:
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute(f"SELECT count(*) AS n FROM {table} WHERE app_id = %s",
                         (app_id,)).fetchone()["n"]


def test_split_ne_change_pas_un_octet_servi_et_join_revient(app_id):
    avant = _app(app_id, op="get")["app"]
    out = _app(app_id, op="split", parts=PARTS, expected_rev=avant["rev"])
    assert out["target"] == "live" and [f["path"] for f in out["files"]] == [
        p["path"] for p in PARTS]
    apres = _app(app_id, op="get")["app"]
    assert _sha(apres["html"]) == _sha(HTML)
    # Le HTML servi est le même, mais l'app a changé : son `rev` aussi.
    assert apres["rev"] != avant["rev"] and apres["rev"] == out["rev"]
    assert [f["path"] for f in _app(app_id, op="files")["files"]] == [p["path"] for p in PARTS]
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="split")
    assert e.value.code == "already_multifile"
    joint = _app(app_id, op="join", expected_rev=out["rev"])
    assert joint["files"] is None
    assert _app(app_id, op="get")["app"]["html"] == HTML
    assert _app(app_id, op="files")["files"] is None
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="put_source", path="a.js", content="x")
    assert e.value.code == "single_file_app"


def test_split_automatique(app_id):
    out = _app(app_id, op="split")
    assert [f["path"].split("-", 1)[1] for f in out["files"]] == [
        "markup.html", "style.css", "script.js", "markup.html"]
    assert _app(app_id, op="get")["app"]["html"] == HTML


def test_source_et_patch_par_fichier_et_sur_l_assemble(app_id):
    _app(app_id, op="split", parts=PARTS)
    plan = _app(app_id, op="source")
    assert [f["path"] for f in plan["files"]] == [p["path"] for p in PARTS]
    lu = _app(app_id, op="source", path="tabs/x.js", lines=[1, 3])
    assert lu["source"]["path"] == "tabs/x.js" and "x(); shared();" in lu["source"]["text"]
    # Sans `path`, la recherche porte sur le HTML assemblé, comme avant.
    assert _app(app_id, op="source", search="shared")["source"]["matches"]
    # Avec `path` : dans ce fichier seul (`shared();` y est unique).
    r = _app(app_id, op="patch", path="tabs/x.js",
             edits=[{"find": "shared();", "replace": "shared2();"}])
    assert (r["replaced"], r["target"]) == (1, "live")
    html = _app(app_id, op="get")["app"]["html"]
    assert html == HTML.replace("x(); shared();", "x(); shared2();")
    # Sans `path` : jugé sur l'assemblé, rendu au bon fichier.
    r = _app(app_id, op="patch", edits=[{"find": "seo();", "replace": "seo2();"}],
             expected_rev=r["rev"])
    assert r["replaced"] == 1
    lu = _app(app_id, op="source", path="tabs/seo.js", lines=[1, 3])
    assert "seo2();" in lu["source"]["text"]
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="patch", edits=[{"find": "<script>\n(function () { // SEO",
                                         "replace": "<script>\n(function () { // SEO!"}])
    assert e.value.code == "invalid_edits"
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="patch", path="nope.js", edits=[{"find": "a", "replace": "b"}])
    assert e.value.code == "unknown_file"
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="update", html="<p>tout</p>")
    assert e.value.code == "multifile_app"


def test_poser_retirer_deplacer(app_id):
    rev = _app(app_id, op="split", parts=PARTS)["rev"]
    out = _app(app_id, op="put_source", path="tabs/g2.js", content="(function(){g2();})();\n",
               after="tabs/x.js", expected_rev=rev)
    assert [f["path"] for f in out["files"]][5] == "tabs/g2.js"
    assert "g2();" in _app(app_id, op="get")["app"]["html"]
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="put_source", path="tabs/x.js", content="y", expected_rev=rev)
    assert e.value.code == "conflict"
    out = _app(app_id, op="move_source", path="tabs/g2.js", new_path="tabs/g2-reviews.js",
               before="tabs/seo.js")
    assert [f["path"] for f in out["files"]][3] == "tabs/g2-reviews.js"
    out = _app(app_id, op="delete_source", path="tabs/g2-reviews.js")
    assert _app(app_id, op="get")["app"]["html"] == HTML
    # Le plafond de l'app porte sur le HTML ASSEMBLÉ : des fichiers chacun sous
    # `MAX_FICHIER` le remplissent jusqu'à `MAX_HTML` pile, un caractère de plus est refusé.
    reste, pads = A.MAX_HTML - len(HTML), []
    while reste:
        taille = min(reste, A.apps_arbre.MAX_FICHIER)
        pads.append(f"pad{len(pads) + 1}.js")
        _app(app_id, op="put_source", path=pads[-1], content="y" * taille)
        reste -= taille
    assert len(pads) > 1
    assert len(_app(app_id, op="get")["app"]["html"]) == A.MAX_HTML
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="put_source", path="trop.js", content="y")
    assert e.value.code == "html_too_large"
    for pad in pads:
        _app(app_id, op="delete_source", path=pad)
    assert _app(app_id, op="get")["app"]["html"] == HTML
    for kw, code in (({"op": "put_source", "path": "../x.js", "content": "x"}, "invalid_path"),
                     ({"op": "put_source", "path": "big.js",
                       "content": "x" * (A.apps_arbre.MAX_FICHIER + 1)}, "file_too_large"),
                     ({"op": "delete_source", "path": "nope.js"}, "unknown_file")):
        with pytest.raises(AuthzDenied) as e:
            _app(app_id, **kw)
        assert e.value.code == code


def test_les_revisions_ne_stockent_que_ce_qui_change(app_id):
    _app(app_id, op="split", parts=PARTS)
    blobs = _compte("app_blobs", app_id)
    assert blobs == len(PARTS)
    for i in range(5):
        _app(app_id, op="patch", path="tabs/x.js",
             edits=[{"find": "x(", "replace": "xx("}])
    # Cinq versions de plus : cinq contenus neufs (le seul fichier changé), pas 5 × 6.
    assert _compte("app_blobs", app_id) == blobs + 5
    revs = db.apps.revisions(app_id)
    assert len(revs) == 6
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        rows = c.execute("SELECT html, tree_id FROM app_revisions WHERE app_id = %s "
                         "ORDER BY id DESC", (app_id,)).fetchall()
    # Les révisions de l'app découpée ne gardent pas de copie du HTML ; la première
    # (l'état d'un seul fichier, avant le découpage) garde le sien.
    assert [bool(r["tree_id"]) for r in rows] == [True] * 5 + [False]
    assert all(r["html"] == "" for r in rows[:5]) and rows[5]["html"] == HTML
    # Une version se relit entière, réassemblée, avec ses fichiers.
    v = _app(app_id, op="revision", revision_id=revs[0]["id"])["revision"]
    assert "xxxxx(" in v["html"] and "xxxxxx(" not in v["html"] and [f["path"] for f in v["files"]] == [p["path"] for p in PARTS]


def test_restaurer_une_version_decoupee_puis_la_version_d_un_seul_fichier(app_id):
    _app(app_id, op="split", parts=PARTS)
    _app(app_id, op="patch", path="tabs/x.js", edits=[{"find": "x(", "replace": "y("}])
    revs = db.apps.revisions(app_id)
    decoupee, seule = revs[0], revs[1]
    _app(app_id, op="restore", revision_id=decoupee["id"])
    assert _app(app_id, op="get")["app"]["html"] == HTML
    assert _app(app_id, op="files")["files"] is not None
    # Le retour arrière vers l'app d'un seul fichier : l'arbre tombe.
    _app(app_id, op="restore", revision_id=seule["id"])
    assert _app(app_id, op="get")["app"]["html"] == HTML
    assert _app(app_id, op="files")["files"] is None


def test_le_brouillon_porte_son_arbre_et_la_publication_le_rend_vivant(app_id):
    _app(app_id, op="set_drafts", enabled=True)
    out = _app(app_id, op="split", parts=PARTS)
    assert out["target"] == "draft"
    # Les lecteurs gardent l'app d'un seul fichier.
    vivant = _app(app_id, op="get")
    assert vivant["app"]["html"] == HTML and vivant["draft"]["rev"] == out["rev"]
    assert db.apps.get(app_id)["tree_id"] is None
    r = _app(app_id, op="patch", path="tabs/seo.js",
             edits=[{"find": "seo();", "replace": "seo3();"}], expected_rev=out["rev"])
    assert r["target"] == "draft"
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="put_source", path="z.txt", content="z", expected_rev=vivant["app"]["rev"])
    assert e.value.code == "draft_exists"
    assert [f["path"] for f in _app(app_id, op="files")["files"]] == [p["path"] for p in PARTS]
    assert _app(app_id, op="files", draft=False)["files"] is None
    _app(app_id, op="publish", expected_rev=r["rev"])
    publie = db.apps.get(app_id)
    assert publie["tree_id"] is not None and "seo3();" in publie["html"]
    # Un brouillon abandonné ne laisse aucun arbre derrière lui.
    d = _app(app_id, op="put_source", path="z.txt", content="z")
    arbres = _compte("app_trees", app_id)
    assert _app(app_id, op="delete_draft", expected_rev=d["rev"])["ok"] is True
    assert _compte("app_trees", app_id) == arbres - 1


def test_le_budget_compte_les_octets_gardes_pas_la_taille_assemblee(app_id, monkeypatch):
    """Dix versions d'une app de 600 Ko qui ne changent qu'une ligne : sous un budget de
    1 Mo, la taille assemblée (6 Mo) n'en garderait qu'un ou deux ; les octets réellement
    gardés (un arbre + dix petites lignes) les gardent toutes."""
    monkeypatch.setattr(db.apps, "BUDGET_REVISIONS", 1_000_000)
    monkeypatch.setattr(db.apps, "PLANCHER_ORDINAIRES", 0)
    gros = "\n".join([HTML] + ["// " + "z" * 300] * 2000)
    _app(app_id, op="update", html=gros)
    parts = PARTS[:-1] + [{"path": "pad.js", "from_line": 13},
                          {"path": "pad2.js", "from_line": 1013}]
    _app(app_id, op="split", parts=parts)
    for i in range(10):
        _app(app_id, op="patch", path="tabs/x.js", edits=[{"find": "x(", "replace": "xx("}])
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        rows = c.execute("SELECT tree_id FROM app_revisions WHERE app_id = %s",
                         (app_id,)).fetchall()
    # Les dix versions découpées tiennent (≈ 600 Ko une fois, puis une ligne chacune) ; les
    # deux copies entières d'avant le découpage (dont une de 600 Ko) passent le budget.
    assert sum(1 for r in rows if r["tree_id"]) == 10
    assert sum(1 for r in rows if not r["tree_id"]) == 0
    assert _sha(_app(app_id, op="get")["app"]["html"]) == _sha(
        gros.replace("x(", "x" * 11 + "(", 1))


def test_le_rev_change_quand_on_renomme_sans_changer_le_html(app_id):
    rev = _app(app_id, op="split", parts=PARTS)["rev"]
    out = _app(app_id, op="move_source", path="tabs/x.js", new_path="tabs/twitter.js",
               expected_rev=rev)
    assert out["rev"] != rev
    assert _app(app_id, op="get")["app"]["html"] == HTML
    with pytest.raises(AuthzDenied) as e:
        _app(app_id, op="patch", edits=[{"find": "x();", "replace": "t();"}], expected_rev=rev)
    assert e.value.code == "conflict"


# ── Une app à sections, découpée : les mêmes retraits, rôle par rôle ─────────────

SECTIONS = "\n".join([
    "<main><h1>Desk</h1>",
    '<section data-oto-section="pipeline">PIPELINE</section>',
    '<section data-oto-section="admin">ADMIN-SECRET',
    '<script data-oto-section="admin">',
    'const marge = "ADMIN-SCRIPT";',
    "</script></section>",
    '<script data-oto-section="*">',
    "const commun = 1;",
    "</script>",
    '<script data-oto-section="admin">const cle = "ADMIN-INLINE";</script>',
    "</main>",
])


@pytest.fixture
def jumelles(live, monkeypatch):
    from oto_mcp import org_store
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.apps_manifeste import forme
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    from oto_mcp.datastore.core import make_store
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    u = uuid.uuid4().hex[:8]
    auteur, chef, membre = f"auteur_{u}", f"chef_{u}", f"membre_{u}"
    for s in (auteur, chef, membre):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    ns_id = db.create_datastore("user", auteur, f"fiches_{u}", context_org_id=org)
    make_store(auteur).set_schema(str(ns_id), {"fields": [{"key": "name", "type": "text"}]})
    clean, problems = forme({
        "tables": {"fiches": {"table": str(ns_id), "fields": ["name"]}},
        "roles": {"admin": {"label": "Admin", "sections": ["pipeline", "admin"]},
                  "user": {"label": "User", "sections": ["pipeline"]}},
        "default_role": "user"})
    assert problems == []
    clean["tables"]["fiches"]["table"] = str(ns_id)
    ids = [int(db.apps.create(("user", auteur), org, title=f"Desk {u} {k}", manifest=clean,
                              html=SECTIONS, thumbnail=None, by=auteur)["id"])
           for k in ("seul", "decoupe")]

    def ctx(sub):
        return ResolvedCtx(sub=sub, org_id=org, channel="rest")

    for app in ids:
        for s in (chef, membre):
            R._resources(ctx(auteur), ResourceInputV2(
                op="share", resource_type="app", resource_id=str(app), audience="person",
                email=f"{s}@example.test", role="contributor"))
        A._app(ctx(auteur), A.AppInput(op="set_role", app_id=app, principal_type="user",
                                       principal_id=chef, role="admin"))
    A._app(ctx(auteur), A.AppInput(op="split", app_id=ids[1], parts=[
        {"path": "head.html", "from_line": 1}, {"path": "admin.html", "from_line": 3},
        {"path": "commun.js", "from_line": 7}, {"path": "fin.html", "from_line": 10}]))
    return {"ctx": ctx, "auteur": auteur, "chef": chef, "membre": membre, "apps": ids}


def test_une_app_a_sections_decoupee_retire_exactement_comme_sa_jumelle(jumelles):
    j = jumelles
    seule, decoupee = j["apps"]
    assert db.apps.get(decoupee)["tree_id"] is not None
    assert db.apps.get(seule)["tree_id"] is None
    for qui in ("auteur", "chef", "membre"):
        vues = [A._app(j["ctx"](j[qui]), A.AppInput(op="get", app_id=a))["app"]["html"]
                for a in (seule, decoupee)]
        assert vues[0] == vues[1], qui
    membre = A._app(j["ctx"](j["membre"]), A.AppInput(op="get", app_id=decoupee))["app"]["html"]
    assert "ADMIN" not in membre and "PIPELINE" in membre and "commun" in membre
    for role in ("admin", "user"):
        vues = [A._app(j["ctx"](j["auteur"]), A.AppInput(op="get", app_id=a, as_role=role))
                ["app"]["html"] for a in (seule, decoupee)]
        assert vues[0] == vues[1], role


def test_un_lecteur_ne_lit_ni_les_fichiers_ni_un_fichier(jumelles):
    j = jumelles
    decoupee = j["apps"][1]
    for kw, code in (({"op": "files"}, "forbidden"),
                     ({"op": "source", "path": "admin.html"}, "files_editors_only")):
        with pytest.raises(AuthzDenied) as e:
            A._app(j["ctx"](j["membre"]), A.AppInput(app_id=decoupee, **kw))
        assert e.value.code == code
    # Sans `path`, le lecteur lit ce que `get` lui sert, sans la liste des fichiers.
    lu = A._app(j["ctx"](j["membre"]), A.AppInput(op="source", app_id=decoupee,
                                                    search="ADMIN"))
    assert lu["source"]["matches"] == 0 and "files" not in lu


def test_un_patch_qui_laisse_un_script_non_classe_est_refuse_comme_avant(jumelles):
    j = jumelles
    with pytest.raises(AuthzDenied) as e:
        A._app(j["ctx"](j["auteur"]), A.AppInput(
            op="put_source", app_id=j["apps"][1], path="fuite.html",
            content="<script>const fuite = 1;</script>\n", before="fin.html"))
    assert e.value.code == "sections_not_classified"


def test_l_app_d_une_org_suspendue_refuse_aussi_les_gestes_sur_ses_fichiers(live):
    """Les gestes sur les fichiers passent la garde de l'org DE L'APP, comme `patch` et
    `source` : un éditeur (invité d'une autre org compris) ne découpe ni ne réécrit
    l'app d'une org suspendue."""
    from oto_mcp import org_store, org_suspension
    u = uuid.uuid4().hex[:8]
    sub = f"susp_{u}"
    db.upsert_user(sub, email=f"{sub}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=sub)
    org_store.add_org_member(org, sub, "org_admin")
    ctx = ResolvedCtx(sub=sub, org_id=org, channel="rest")
    app = int(A._app(ctx, A.AppInput(op="create", title="Susp", manifest={},
                                     html=HTML))["app"]["id"])
    A._app(ctx, A.AppInput(op="split", app_id=app, parts=PARTS))
    org_store.suspend_org(org, by="test", reason="trial")
    org_suspension.invalider()
    try:
        for kw in ({"op": "files"}, {"op": "join"},
                   {"op": "put_source", "path": "z.js", "content": "z"},
                   {"op": "delete_source", "path": "foot.html"},
                   {"op": "move_source", "path": "foot.html", "new_path": "fin.html"}):
            with pytest.raises(AuthzDenied) as e:
                A._app(ctx, A.AppInput(app_id=app, **kw))
            assert e.value.code == "org_suspended", kw
    finally:
        org_store.resume_org(org)
        org_suspension.invalider()
    assert [f["path"] for f in A._app(ctx, A.AppInput(op="files", app_id=app))["files"]] \
        == [p["path"] for p in PARTS]
