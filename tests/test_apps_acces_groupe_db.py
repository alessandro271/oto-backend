"""Juger l'accès aux tableaux d'une app ne coûte pas une requête par tableau — contre un
PostgreSQL réel, à 3, 144 et `MAX_TABLES` tableaux déclarés :

- **l'écriture** (`validate`, `create`, `update`) : chaque tableau se résout pour
  l'auteur en une requête groupée (`DatastorePg.trouver_plusieurs`), son org se juge
  d'un coup (`ownership.orgs_ou_vivent_les_tableaux`) ;
- **l'ouverture par un éditeur** d'une app qui prête : le prêt de chaque tableau se
  juge d'un coup (`apps_appel._preteurs`) ;
- **le journal des lectures** (`op=reads` par numéros) : la gouvernance de chaque
  tableau se juge d'un coup (`can_govern_many`).

Le nombre de requêtes de chacun de ces chemins est le même à 3, 144 et 300 tableaux —
l'écriture d'un éditeur qui n'a aucun des tableaux comprise (`_auteur_garde`).
L'équivalence des verdicts avec le jugement tableau par tableau vit dans
`test_apps_acces_equivalence_db.py`.
"""
from __future__ import annotations

import time
import uuid

import psycopg
import pytest

from _apps_standard import conforme

from oto_mcp.capabilities import apps_manifeste as M

TAILLES = (3, 144, M.MAX_TABLES)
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


@pytest.fixture(scope="module")
def erp(live):
    """Une org, son admin `auteur`, et `MAX_TABLES` tableaux d'org de 15 champs —
    posés directement en base : le banc mesure le jugement, pas la création."""
    from oto_mcp import db, org_store
    u = uuid.uuid4().hex[:8]
    auteur, editeur = f"auteur_{u}", f"editeur_{u}"
    for s in (auteur, editeur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"erp_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    schema = {"fields": [{"key": c, "type": "text"} for c in CHAMPS]}
    ids = []
    for i in range(M.MAX_TABLES):
        ns = db.create_datastore("org", str(org), f"table_{i}_{u}")
        db.set_datastore_schema(ns, schema)
        ids.append(ns)
    # `editeur` : éditeur des apps, sans aucun de leurs tableaux (`_auteur_garde`).
    return {"auteur": auteur, "editeur": editeur, "org": org, "ids": ids}


def _manifeste(ids):
    return {"title": "ERP", "tables": {
        f"t{i:03d}": {"table": str(ns), "fields": CHAMPS,
                      "set": {CHAMPS[0]: ["a_faire", "termine"]}, "add": CHAMPS[:5]}
        for i, ns in enumerate(ids)}}


def _app(m, sub=None, **kw):
    from oto_mcp.capabilities import apps as A
    from oto_mcp.capabilities._types import ResolvedCtx
    return A._app(ResolvedCtx(sub=sub or m["auteur"], org_id=m["org"]), A.AppInput(**kw))


def _mesure(requetes, fn):
    t0, n0 = time.perf_counter(), requetes["n"]
    out = fn()
    return out, requetes["n"] - n0, time.perf_counter() - t0


def test_les_trois_chemins_ne_grandissent_pas_avec_les_tableaux(erp, requetes, monkeypatch):
    from oto_mcp import db
    from oto_mcp.capabilities import resources as R
    monkeypatch.setattr(R.email._gabarits, "send_app_edited_email", lambda to, **kw: True)
    db.apps.poser_apps_act_as(erp["org"], True)
    mesures = {}
    # Un premier passage à blanc : ce qu'un processus lit une fois pour toutes ne se
    # compte pas dans la première taille.
    for n in (TAILLES[0], *TAILLES):
        # Au standard de sécurité : l'app se prête (`act_as`), donc rôles déclarés.
        man = conforme(_manifeste(erp["ids"][:n]))
        out, valider, t_valider = _mesure(requetes, lambda: _app(erp, op="validate",
                                                                manifest=man))
        assert not out.get("problems"), out
        app, creer, t_creer = _mesure(requetes, lambda: _app(
            erp, op="create", title="ERP", manifest=man, html="<p>ERP</p>")["app"])
        assert len(app["manifest"]["tables"]) == n
        man2 = {**man, "title": "ERP 2"}
        _, modifier, _ = _mesure(requetes, lambda: _app(
            erp, op="update", app_id=app["id"], expected_rev=app["rev"], manifest=man2))
        rev = _app(erp, op="get", app_id=app["id"])["app"]["rev"]
        _app(erp, op="act_as", app_id=app["id"], enabled=True, expected_rev=rev)
        vue, ouvrir, t_ouvrir = _mesure(requetes, lambda: _app(
            erp, op="get", app_id=app["id"])["app"])
        assert len(vue["acts_as"]["tables"]) == n
        assert not any(vue["acts_as"]["tables"].values()), vue["acts_as"]["tables"]
        # Un éditeur qui n'a aucun des tableaux : l'app garde son auteur.
        db.grant_resource("app", str(app["id"]), "user", erp["editeur"], role="editor",
                          granted_by=erp["auteur"])
        cur = db.apps.get(int(app["id"]))
        _, sans, _ = _mesure(requetes, lambda: _app(
            erp, erp["editeur"], op="update", app_id=app["id"], expected_rev=cur["rev"],
            manifest={**man, "title": "ERP 3"}))
        cur = db.apps.get(int(app["id"]))
        assert (cur["updated_by"], cur["edited_by"]) == (erp["auteur"], erp["editeur"])
        lu, lire, _ = _mesure(requetes, lambda: _app(
            erp, op="reads", tables=[str(ns) for ns in erp["ids"][:n]]))
        assert lu == {"reads": []}
        mesures[n] = {"validate": valider, "create": creer, "update": modifier, "update_editeur_sans_tableaux": sans,
                      "get_editeur": ouvrir, "reads": lire,
                      "temps": (round(t_valider, 3), round(t_creer, 3), round(t_ouvrir, 3))}
    print(f"\nrequêtes par taille : {mesures}")
    petit, grand = mesures[TAILLES[0]], mesures[TAILLES[-1]]
    # Le même nombre de requêtes à 3, 144 et 300 tableaux.
    for chemin in ("validate", "create", "update", "update_editeur_sans_tableaux",
                   "get_editeur", "reads"):
        assert grand[chemin] == petit[chemin], (chemin, mesures)
        assert mesures[144][chemin] == petit[chemin], (chemin, mesures)
    # À 300 tableaux : sous la seconde, chaque chemin (PG local).
    assert all(t < 1.0 for t in grand["temps"]), grand
