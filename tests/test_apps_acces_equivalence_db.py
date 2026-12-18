"""Les jugements GROUPÉS de l'accès aux tableaux d'une app rendent, cas par cas, le
verdict du jugement tableau par tableau — contre un PostgreSQL réel.

Une matrice de principals (admin d'org, membre, membre d'équipe, personne d'une autre
org, personne d'aucune org) × tableaux (d'org, d'équipe, perso avec et sans org de
rangement, d'une autre org, partagé à une personne / à l'org / à l'équipe en lecture,
écriture ou gérance, partage retiré, partage échu, org archivée, plateforme, tableau
supprimé, tableau NOMMÉ par les chiffres d'un autre), et pour chaque cellule :

- `apps_manifeste.auteur` (problèmes ET manifeste rangé), résolution groupée contre
  résolution tableau par tableau (`trouver_plusieurs` éteint) ;
- `can_access_many` / `can_govern_many` contre `can_access` / `can_govern` ;
- `apps_appel._preteurs` contre `apps_appel._preteur` ;
- `apps._gouverne_les_tableaux` contre `can_govern`.
"""
from __future__ import annotations

import copy
import uuid

import pytest


@pytest.fixture(scope="module")
def monde(live):
    from oto_mcp import db, group_store, org_store
    from oto_mcp.db._conn import _connect
    from oto_mcp.ownership import TYPE_RESSOURCE_DATASTORE as DS
    u = uuid.uuid4().hex[:8]
    p = {k: f"{k}_{u}" for k in ("adm", "mem", "tm", "out", "extb")}
    for s in p.values():
        db.upsert_user(s, email=f"{s}@example.test")
    A = org_store.create_org(f"a_{u}", created_by=p["adm"])
    B = org_store.create_org(f"b_{u}", created_by=p["extb"])
    Z = org_store.create_org(f"z_{u}", created_by=p["extb"])
    O = org_store.create_org(f"o_{u}", created_by=p["out"])
    org_store.add_org_member(A, p["adm"], "org_admin")
    org_store.add_org_member(A, p["mem"], "org_member")
    org_store.add_org_member(A, p["tm"], "org_member")
    org_store.add_org_member(B, p["extb"], "org_admin")
    org_store.add_org_member(Z, p["extb"], "org_admin")
    org_store.add_org_member(O, p["out"], "org_admin")
    T = group_store.create_group(A, f"equipe_{u}")
    group_store.add_group_member(T, p["tm"])
    T2 = group_store.create_group(A, f"autre_equipe_{u}")

    t: dict[str, int] = {}

    def tableau(cle, owner_type, owner_id, ctx=None, nom=None):
        t[cle] = db.create_datastore(owner_type, str(owner_id), nom or f"{cle}_{u}",
                                     context_org_id=ctx)
        db.set_datastore_schema(t[cle], {"fields": [{"key": "f", "type": "text"},
                                                    {"key": "n", "type": "number"}],
                                         "key": "f"})

    def partage(cle, ptype, pid, role):
        db.grant_resource(DS, str(t[cle]), ptype, str(pid), role=role, granted_by=p["extb"])

    tableau("a_org", "org", A)
    tableau("a_team", "group", T)
    tableau("a_team2", "group", T2)
    tableau("p_ctx", "user", p["mem"], ctx=A)
    tableau("p_noctx", "user", p["mem"])
    tableau("p_other", "user", p["extb"], ctx=B)
    tableau("b_org", "org", B)
    for cle, ptype, pid, role in (("b_user_r", "user", p["mem"], "viewer"),
                                  ("b_user_w", "user", p["mem"], "editor"),
                                  ("b_user_mgr", "user", p["mem"], "manager"),
                                  ("b_org_r", "org", A, "viewer"),
                                  ("b_org_w", "org", A, "editor"),
                                  ("b_org_mgr", "org", A, "manager"),
                                  ("b_grp", "group", T, "viewer"),
                                  ("b_grp_w", "group", T, "editor"),
                                  ("b_revoked", "user", p["mem"], "editor"),
                                  ("b_expired", "user", p["mem"], "editor")):
        tableau(cle, "org", B)
        partage(cle, ptype, pid, role)
    db.revoke_resource_grant(DS, str(t["b_revoked"]), "user", p["mem"])
    with _connect() as conn:
        conn.execute("UPDATE resource_grants SET expires_at = NOW() - interval '1 day' "
                     "WHERE resource_type = %s AND resource_id = %s",
                     (DS, str(t["b_expired"])))
    tableau("z_arch", "org", Z)
    partage("z_arch", "org", A, "viewer")
    org_store.archive_org(Z)
    tableau("plat", "platform", "platform")
    # Un tableau de A NOMMÉ par les chiffres d'un tableau partagé à `mem` : ambigu pour lui.
    tableau("digits", "org", A, nom=str(t["b_user_r"]))
    tableau("deleted", "org", A)
    db.delete_datastore_by_id(t["deleted"])
    # Le contexte d'appel de chacun : son org.
    contextes = [(p["adm"], A), (p["mem"], A), (p["tm"], A), (p["out"], O),
                 (p["extb"], B)]
    return {"p": p, "t": t, "orgs": {"A": A, "B": B, "Z": Z, "O": O},
            "contextes": contextes}


def _manifeste(t):
    from oto_mcp.capabilities.apps_manifeste import forme
    tables = {cle: {"table": str(ns), "fields": ["f", "n"]} for cle, ns in t.items()}
    # Un champ inconnu, un tableau déclaré sans liste de champs, une clé métier posée.
    tables["inconnu"] = {"table": str(t["a_org"]), "fields": ["f", "absent"]}
    tables["sans_champs"] = {"table": str(t["b_user_r"])}
    tables["a_team"]["add"] = ["f"]
    # Des chiffres hors de la forme canonique : zéro en tête, hors d'un entier.
    tables["zero_en_tete"] = {"table": "0" + str(t["a_org"])}
    tables["trop_long"] = {"table": "1" * 25}
    raw = {"tables": tables,
           # Des périmètres de lignes : jugés sur le schéma (type, clé métier).
           "roles": {"r": {"label": "R", "rows": {"a_org": {"n": "$email"},
                                                   "a_team": {"n": "$email"}}}},
           "default_role": "r"}
    clean, problems = forme(raw)
    assert problems == [], problems
    return clean


def _auteur(sub, org, project_org, clean, groupe: bool, monkeypatch):
    from oto_mcp import session_org
    from oto_mcp.datastore.core import DatastorePg
    with monkeypatch.context() as mp:
        if not groupe:
            mp.setattr(DatastorePg, "trouver_plusieurs", lambda self, refs: {})
        jeton = session_org.set_call_org(org)
        try:
            c = copy.deepcopy(clean)
            return M_auteur(sub, project_org, c), c
        finally:
            session_org.reset_call_org(jeton)


def M_auteur(*a):
    from oto_mcp.capabilities import apps_manifeste as M
    return M.auteur(*a)


def test_auteur_groupe_rend_le_verdict_tableau_par_tableau(monde, monkeypatch):
    from oto_mcp import session_org
    from oto_mcp.datastore.core import make_store
    clean = _manifeste(monde["t"])
    cellules = 0
    tranches_rapides = 0
    for sub, org in monde["contextes"]:
        jeton = session_org.set_call_org(org)
        try:
            tranches_rapides += len(make_store(sub).trouver_plusieurs(
                [x["table"] for x in clean["tables"].values()]))
        finally:
            session_org.reset_call_org(jeton)
        for project_org in (monde["orgs"]["A"], monde["orgs"]["B"], None):
            vieux = _auteur(sub, org, project_org, clean, False, monkeypatch)
            neuf = _auteur(sub, org, project_org, clean, True, monkeypatch)
            assert neuf == vieux, (sub, project_org)
            cellules += len(clean["tables"])
    # La voie groupée a réellement servi (sinon le banc ne comparerait rien).
    assert tranches_rapides > 20, tranches_rapides
    print(f"\nauteur : {cellules} cellules (principal × org de l'app × tableau) "
          f"identiques, {tranches_rapides} résolues par la voie groupée")


def test_acces_et_gouvernance_groupes_rendent_le_verdict_unitaire(monde):
    from oto_mcp import db, ownership
    from oto_mcp.capabilities import apps as A
    DS = ownership.TYPE_RESSOURCE_DATASTORE
    ids = list(monde["t"].values())
    lus = db.datastore_owners(ids)
    owners = {str(n): ownership.proprietaire_de_ligne(lus[n]) if n in lus else None
              for n in ids}
    cellules = 0
    for sub in monde["p"].values():
        gouv = ownership.can_govern_many(sub, DS, owners)
        gere = A._gouverne_les_tableaux(sub)
        gere.juger(ids)
        for want in ("read", "write"):
            acces = ownership.can_access_many(
                sub, DS, {k: o for k, o in owners.items() if o is not None}, want)
            for n in ids:
                attendu = ownership.can_access(sub, DS, str(n), want)
                assert acces.get(str(n), False) == attendu, (sub, n, want)
                cellules += 1
        for n in ids:
            attendu = ownership.can_govern(sub, DS, str(n))
            assert gouv[str(n)] == attendu, (sub, n, "govern")
            assert gere(n) == attendu, (sub, n, "govern memo")
            cellules += 1
    print(f"\ncan_access/can_govern : {cellules} cellules identiques")


def test_preteurs_rend_le_verdict_de_preteur(monde):
    from oto_mcp.capabilities import apps_appel as C
    clean = _manifeste(monde["t"])
    # Un manifeste STOCKÉ ne porte que des numéros résolus (`auteur` les range) : les
    # chiffres hors forme canonique ne viennent jamais jusqu'au prêt.
    for hors_forme in ("zero_en_tete", "trop_long"):
        del clean["tables"][hors_forme]
    app = {"id": 0, "manifest": clean}
    cellules = 0
    for qui in [*monde["p"].values(), None]:
        de_l_app = (qui, "") if qui else (None, "nobody lends their access to this app")
        for want in ("read", "write"):
            groupe = C._preteurs(app, clean["tables"], want, de_l_app)
            for alias, t in clean["tables"].items():
                assert groupe[alias] == C._preteur(app, str(t["table"]), t, want,
                                                   de_l_app), (qui, alias, want)
                cellules += 1
    print(f"\n_preteurs : {cellules} cellules identiques")
