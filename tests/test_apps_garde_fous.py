"""Le standard de sécurité d'une app (`capabilities/apps_garde_fous.py`) : ce que le
manifeste ouvre à qui ne modifie pas l'app. Logique pure, sur des manifestes
normalisés (`apps_manifeste.forme`). On juge la règle, le tableau, le geste et le rôle
de chaque violation, pas leur phrase — sauf ce que le message DOIT porter."""
import pytest

from oto_mcp.capabilities import apps_garde_fous as G
from oto_mcp.capabilities.apps_manifeste import forme


def _m(raw: dict) -> dict:
    clean, problems = forme(raw)
    assert problems == []
    return clean


def _regles(raw: dict) -> list[tuple]:
    return [(v["rule"], v["table"], v["role"], v.get("field"))
            for v in G.violations(_m(raw))]


TABLES = {
    "projects": {"table": "13", "fields": ["name", "status", "owner_email"],
                 "set": {"status": "text"}, "add": ["name"]},
    "user_roles": {"table": "12", "add": ["user_id", "role"], "set": {"role": ["admin", "user"]}},
    "notes": {"table": "14", "fields": ["body"]},
}
LECTURE_SEULE = {"set": {}, "add": []}


@pytest.mark.parametrize("alias", ["user_roles", "roles", "permissions", "role_permissions",
                                   "sessions", "auth_nonces", "refresh_tokens", "profiles",
                                   "users", "api_keys", "invitations", "partner_access",
                                   "acces", "droits", "utilisateurs", "profils",
                                   "login_attempts", "password_resets", "user_accounts",
                                   "capabilities"])
def test_les_noms_sensibles(alias):
    assert G.nature(alias)


@pytest.mark.parametrize("alias", ["projects", "leads", "invoices", "notes", "comptes_rendus",
                                   "comptes", "deals", "invit"])
def test_les_noms_ordinaires(alias):
    assert G.nature(alias) is None


# ── Chaque violation ────────────────────────────────────────────────────────

def test_ecrire_sans_roles_une_violation_par_tableau_et_le_depot_de_fichiers():
    assert _regles({"tables": TABLES}) == [
        ("writes_without_roles", "projects", None, None),
        ("writes_without_roles", "user_roles", None, None)]
    vs = G.violations(_m({"tables": {"notes": TABLES["notes"]}, "files": True}))
    assert [(v["rule"], v["table"], v["op"]) for v in vs] == [
        ("writes_without_roles", None, "upload")]
    assert G.violations(_m({"tables": {"notes": TABLES["notes"]}})) == []


def test_le_role_par_defaut_qui_ecrit_sans_perimetre():
    raw = {"tables": {"projects": TABLES["projects"]},
           "roles": {"viewer": {}, "admin": {}}, "default_role": "viewer"}
    (v,) = G.violations(_m(raw))
    assert (v["rule"], v["table"], v["op"], v["role"]) == ("default_role_writes", "projects",
                                                           "set,add", "viewer")
    assert "roles.viewer.rows.projects" in v["fix"] and '"set": {}' in v["fix"]
    # Ses propres lignes seulement : au standard.
    raw["roles"]["viewer"] = {"rows": {"projects": {"owner_email": "$email"}}}
    assert G.violations(_m(raw)) == []


def test_un_tableau_de_droits_n_est_ecrit_que_par_un_admin_meme_avec_un_perimetre():
    raw = {"tables": {"user_roles": TABLES["user_roles"], "notes": TABLES["notes"]},
           "roles": {"viewer": {"tables": {"user_roles": LECTURE_SEULE, "notes": True}},
                     "member": {"rows": {"user_roles": {"user_id": "$email"}},
                                "tables": {"user_roles": {"set": {}}, "notes": True}},
                     "admin": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_table_write", "user_roles", "member", None)]
    # Le rôle par défaut n'est jamais un administrateur, même nommé ainsi.
    raw2 = {"tables": {"user_roles": TABLES["user_roles"]},
            "roles": {"admin": {"rows": {"user_roles": {"user_id": "$email"}},
                                "tables": {"user_roles": {"set": {}}}}},
            "default_role": "admin"}
    assert _regles(raw2) == [("access_table_write", "user_roles", "admin", None)]


def test_un_champ_qui_decide_d_un_acces():
    raw = {"tables": {"crm": {"table": "1", "fields": ["is_admin", "note", "owner"],
                              "set": {"is_admin": ["oui", "non"], "note": "text"}}},
           "roles": {"viewer": {"rows": {"crm": {"owner": "$email"}}}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", "crm", "viewer", "is_admin")]
    raw["roles"]["viewer"]["tables"] = {"crm": {"set": {"note": "text"}}}
    assert G.violations(_m(raw)) == []



@pytest.mark.parametrize("champ", ["role", "roles", "admin", "access", "scope", "grants"])
def test_le_role_d_un_contact_dans_un_crm_n_est_pas_un_droit(champ):
    """Faux positif : le `role` d'un contact (son poste), le `scope` d'un projet, les
    `grants` d'un dossier sont des DONNÉES — l'app ne tire aucun droit d'une ligne, ses
    rôles viennent des partages. Ni la clé de manifeste `roles` ni une déclaration de
    rôle : un rôle `member` qui les écrit sur un tableau ordinaire est au standard."""
    raw = {"tables": {"contacts": {"table": "1", "fields": ["name", champ],
                                   "set": {champ: "text", "name": "text"},
                                   "add": ["name", champ]}},
           "roles": {"viewer": {"tables": {"contacts": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    # Le même nom sur un tableau de comptes ou de profils décide d'un accès.
    raw["tables"] = {"profiles": raw["tables"]["contacts"]}
    raw["roles"]["viewer"]["tables"] = {"profiles": LECTURE_SEULE}
    assert _regles(raw) == [("access_field_write", "profiles", "member", champ)]


@pytest.mark.parametrize("champ", ["is_admin", "permissions", "access_level", "user_role"])
def test_un_champ_d_acces_sans_ambiguite_compte_sur_tout_tableau(champ):
    raw = {"tables": {"contacts": {"table": "1", "fields": ["name", champ],
                                   "set": {champ: "text"}}},
           "roles": {"viewer": {"tables": {"contacts": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", "contacts", "member", champ)]

def test_la_colonne_d_un_perimetre_ecrite_par_un_role_sans_perimetre():
    raw = {"tables": {"projects": {**TABLES["projects"], "set": {"owner_email": "text",
                                                                 "status": "text"}}},
           "roles": {"viewer": {"rows": {"projects": {"owner_email": "$email"}},
                                "tables": {"projects": {"set": {"status": "text"}}}},
                     "manager": {}, "admin": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("scope_field_write", "projects", "manager", "owner_email")]
    raw["roles"]["manager"] = {"tables": {"projects": {"set": {"status": "text"}}}}
    assert G.violations(_m(raw)) == []


def test_remove_et_les_gestes_a_venir_ecrivent():
    """`remove` (et toute clé d'écriture qu'un tableau déclarerait) compte comme une
    écriture — jugé sur le manifeste tel qu'il serait servi."""
    m = {"tables": {"projects": {"table": "13", "fields": ["name"], "set": {}, "add": [],
                                 "remove": True}}}
    assert [(v["rule"], v["op"]) for v in G.violations(m)] == [("writes_without_roles",
                                                               "remove")]
    m["roles"] = {"viewer": {"tables": {"projects": {"remove": False}}}, "admin": {}}
    m["default_role"] = "viewer"
    assert G.violations(m) == []


# ── Le chemin au standard ───────────────────────────────────────────────────

def test_un_manifeste_comme_le_genere_tools_migrate_est_au_standard():
    """Le générateur du front (deny-by-default) : `viewer` n'écrit rien, `member` écrit
    les tableaux ordinaires, l'identité et les droits à `admin` seul."""
    raw = {"tables": TABLES,
           "roles": {"viewer": {"label": "Viewer", "tables": {
                         "projects": {"fields": ["name", "status"], **LECTURE_SEULE},
                         "notes": {"fields": ["body"], **LECTURE_SEULE}}},
                     "member": {"label": "Member", "tables": {
                         "projects": {"set": {"status": "text"}, "add": ["name"]},
                         "notes": {"fields": ["body"], **LECTURE_SEULE}}},
                     "admin": {"label": "Admin"}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    assert G.a_surveiller(_m(raw)) == []


def test_ce_qui_reste_un_avertissement():
    raw = {"tables": {"profiles": {"table": "11", "set": {"display_name": "text"}},
                      "crm": {"table": "1", "set": {"api_token": "text"}}},
           "roles": {"viewer": {"tables": {"profiles": LECTURE_SEULE, "crm": LECTURE_SEULE}},
                     "member": {}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    w = G.a_surveiller(_m(raw))
    assert len(w) == 2 and "“profiles”" in w[1] and "api_token" in w[0]


def test_le_message_porte_le_code_chaque_violation_et_sa_correction():
    vs = G.violations(_m({"tables": TABLES}))
    texte = G.message(vs, ["is shared beyond its editors (View or Use)"], "op=update")
    assert texte.startswith("APP_SECURITY_STANDARD: op=update refused")
    for v in vs:
        assert f"table “{v['table']}”" in texte and v["fix"] in texte
    beaucoup = vs * 10
    assert "and 8 more" in G.message(beaucoup, ["lends access (act_as)"], "op=patch")


def test_cent_tableaux_un_refus_borne():
    """Les `roles` à déclarer partent UNE fois (pas dans chaque violation) : le refus
    d'un manifeste de cent tableaux croît comme lui, pas comme son carré ; une app
    privée n'en reçoit qu'un avertissement."""
    import json
    raw = {"tables": {f"t{i:03}": {"table": str(i + 1), "set": {"status": "text"}}
                      for i in range(100)}}
    m = _m(raw)
    vs = G.violations(m)
    roles = G.roles_a_declarer(m)
    assert len(vs) == 100 and roles.count('"t0') == 100
    assert all('"t0' not in v["fix"].replace(f'"{v["table"]}"', "") for v in vs)
    texte = G.message(vs, ["lends access (act_as)"], "op=update", roles)
    assert "and 88 more" in texte and roles in texte and len(texte) < 12_000
    assert len(json.dumps(vs)) < 60_000
    (w,) = G.apercu(vs)
    assert "100 violations" in w and len(w) < 600
    assert G.roles_a_declarer(_m({"tables": {"notes": TABLES["notes"]}})) is None
