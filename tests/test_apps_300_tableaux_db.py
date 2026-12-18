"""Une app qui déclare `MAX_TABLES` tableaux (un ERP migré, un tableau par table
métier), de bout en bout contre un PostgreSQL réel : la valider, la créer, l'ouvrir et
l'appeler ne coûte pas un aller-retour à la base par tableau là où ça compte.

- **L'appel** d'une app ouverte (`apps_appel`) ne touche que l'alias qu'il nomme : son
  nombre de requêtes ne dépend pas du nombre de tableaux déclarés.
- **L'ouverture** (`op=get`) par un lecteur ne juge pas le prêt tableau par tableau
  (`_pret_vu` ne sert qu'aux éditeurs) ; pour un éditeur, ce qui ne dépend pas du
  tableau (l'org permet le prêt, la personne nommée en est membre et gère l'app) est
  jugé une fois, pas une fois par tableau.
- **L'écriture** (`validate`, `create`) résout chaque tableau pour l'auteur : c'est
  O(tableaux), une fois par écriture — borné ici en requêtes ET en temps.
"""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager

import psycopg
import pytest

from _apps_standard import conforme

from oto_mcp.capabilities import apps_manifeste as M

HOTE = "https://manage.oto.cx"   # une origine que le banc déclare (`conftest.ORIGINES_CORS`)
N = M.MAX_TABLES
CHAMPS = [f"champ_metier_{i:02d}" for i in range(15)]


@pytest.fixture
def requetes(monkeypatch):
    compte = {"n": 0}
    execute = psycopg.Cursor.execute

    def compter(self, *a, **k):
        compte["n"] += 1
        return execute(self, *a, **k)
    monkeypatch.setattr(psycopg.Cursor, "execute", compter)
    return compte


@pytest.fixture
def erp(live):
    """Une org, son admin `auteur`, un `lecteur` membre, `MAX_TABLES` tableaux de
    15 champs, et le manifeste qui les déclare tous (champs, `set` et `add`)."""
    from oto_mcp import db, org_store, session_org
    from oto_mcp.datastore.core import make_store
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for s in (auteur, lecteur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"erp_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    org_store.add_org_member(org, lecteur, "org_member")
    schema = {"fields": [{"key": c, "type": "text"} for c in CHAMPS]}
    tables = {}
    jeton = session_org.set_call_org(org)
    try:
        st = make_store(auteur)
        for i in range(N):
            ns = db.create_datastore("org", str(org), f"table_{i}_{u}", context_org_id=org)
            st.set_schema(str(ns), schema)
            tables[f"table_metier_{i:03d}"] = {
                "table": str(ns), "fields": CHAMPS,
                "set": {CHAMPS[0]: ["a_faire", "en_cours", "termine"]}, "add": CHAMPS[:5]}
    finally:
        session_org.reset_call_org(jeton)
    return {"auteur": auteur, "lecteur": lecteur, "org": org,
            # Au standard de sécurité : l'app se prête (`act_as`), donc rôles déclarés.
            "manifest": conforme({"title": "ERP", "tables": tables})}


def _app(m, sub, **kw):
    from oto_mcp.capabilities import apps as A
    from oto_mcp.capabilities._types import ResolvedCtx
    return A._app(ResolvedCtx(sub=sub, org_id=m["org"]), A.AppInput(**kw))


@contextmanager
def _ecran(sub, org):
    """Ce que l'adaptateur REST pose pour l'écran hôte (`test_apps_pret_db._ecran`)."""
    from oto_mcp import client_trace, geste, session_org
    trace = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    vue = session_org.set_view_org(org)
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        session_org.reset_view_org(vue)
        client_trace.reset(trace)


def test_ecrire_ouvrir_et_appeler_une_app_de_max_tables(erp, requetes, monkeypatch):
    m = erp
    t0, n0 = time.perf_counter(), requetes["n"]
    out = _app(m, m["auteur"], op="validate", manifest=m["manifest"])
    valider = (time.perf_counter() - t0, requetes["n"] - n0)
    assert not out.get("problems"), out
    t0, n0 = time.perf_counter(), requetes["n"]
    app = _app(m, m["auteur"], op="create", title="ERP", manifest=m["manifest"], html="<p>ERP</p>")["app"]
    creer = (time.perf_counter() - t0, requetes["n"] - n0)
    assert len(app["manifest"]["tables"]) == N
    # L'écriture résout chaque tableau pour l'auteur : bornée, une fois par écriture.
    # Mesuré : ~5 lectures par tableau (résoudre, schéma, org du tableau).
    assert valider[1] < 6 * N + 100 and creer[1] < 6 * N + 100, (valider, creer)
    assert valider[0] < 5 and creer[0] < 5, (valider, creer)

    from oto_mcp import db
    # Ouvrir l'app : le lecteur ne paie rien par tableau, même quand l'app prête.
    db.apps.poser_apps_act_as(m["org"], True)
    rev = _app(m, m["auteur"], op="get", app_id=app["id"])["app"]["rev"]
    _app(m, m["auteur"], op="act_as", app_id=app["id"], enabled=True, expected_rev=rev)
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    R._resources(ResolvedCtx(sub=m["auteur"], org_id=m["org"]),
                 ResourceInputV2(op="share", resource_type="app", resource_id=str(app["id"]),
                                 audience="person", role="viewer",
                                 email=f"{m['lecteur']}@example.test"))
    n0 = requetes["n"]
    vue = _app(m, m["lecteur"], op="get", app_id=app["id"])["app"]
    ouvrir_lecteur = requetes["n"] - n0
    assert "acts_as" not in vue
    # Avant : le prêt jugé tableau par tableau pour rien, ~12 lectures par tableau.
    assert ouvrir_lecteur < 60, ouvrir_lecteur
    # L'appel ne touche que l'alias qu'il nomme.
    from oto_mcp.capabilities import apps_appel as C
    alias = next(iter(m["manifest"]["tables"]))
    n0 = requetes["n"]
    with _ecran(m["lecteur"], m["org"]):
        lu = C._call(ResolvedCtx(sub=m["lecteur"], org_id=m["org"], channel="rest"),
                     C.AppCallInput(app_id=app["id"], action="read_rows", table=alias,
                                    options={}))
    appeler = requetes["n"] - n0
    assert lu["rows"] == [] and appeler < 60, appeler
    # L'éditeur voit le prêt tableau par tableau ; ce qui ne dépend pas du tableau est
    # jugé une fois (mesuré : ~7 lectures par tableau, contre ~12 avant).
    t0, n0 = time.perf_counter(), requetes["n"]
    vue = _app(m, m["auteur"], op="get", app_id=app["id"])["app"]
    ouvrir_editeur = (time.perf_counter() - t0, requetes["n"] - n0)
    assert len(vue["acts_as"]["tables"]) == N
    assert not any(vue["acts_as"]["tables"].values()), vue["acts_as"]["tables"]
    assert ouvrir_editeur[1] < 8 * N + 100 and ouvrir_editeur[0] < 5, ouvrir_editeur
    print(f"\n{N} tableaux — validate {valider}, create {creer}, get lecteur "
          f"{ouvrir_lecteur} req, appel {appeler} req, get éditeur {ouvrir_editeur}")
