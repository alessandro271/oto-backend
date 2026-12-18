"""Garde-fous d'une app (`capabilities/apps_garde_fous.py`) : ce que le manifeste ouvre
à qui ne modifie pas l'app, quand ça touche l'identité ou les droits. Logique pure,
sur des manifestes normalisés (`apps_manifeste.forme`). On juge la PRÉSENCE des
avertissements et le tableau qu'ils nomment, pas leur phrase."""
import pytest

from oto_mcp.capabilities import apps_garde_fous as G
from oto_mcp.capabilities.apps_manifeste import forme


def _m(raw: dict) -> dict:
    clean, problems = forme(raw)
    assert problems == []
    return clean


SANS_ROLES = {"tables": {
    "profiles": {"table": "11", "set": {"email": "text", "display_name": "text"}},
    "user_roles": {"table": "12", "add": ["user_id", "role"], "set": {"role": ["admin", "user"]}},
    "projects": {"table": "13", "set": {"status": "text"}},
    "notes": {"table": "14", "fields": ["body"]},
}}


@pytest.mark.parametrize("alias", ["user_roles", "roles", "permissions", "role_permissions",
                                   "sessions", "auth_nonces", "refresh_tokens", "profiles",
                                   "users", "api_keys", "invitations", "partner_access",
                                   "acces", "droits", "utilisateurs", "profils"])
def test_les_noms_sensibles(alias):
    assert G.nature(alias)


@pytest.mark.parametrize("alias", ["projects", "leads", "invoices", "notes", "comptes_rendus",
                                   "comptes", "deals", "invit"])
def test_les_noms_ordinaires(alias):
    assert G.nature(alias) is None


def test_sans_roles_chaque_lecteur_ecrit_l_identite():
    w = G.sensibles(_m(SANS_ROLES))
    assert sum("“profiles”" in x for x in w) == 1  # une ligne par tableau
    assert any("“user_roles”" in x and "scope its rows" in x for x in w)
    assert not any("“projects”" in x or "“notes”" in x for x in w)


def test_un_champ_qui_decide_d_un_acces_sur_un_tableau_ordinaire():
    w = G.sensibles(_m({"tables": {"crm": {"table": "1", "set": {"is_admin": ["oui", "non"],
                                                                 "note": "text"}}}}))
    assert len(w) == 1 and "is_admin" in w[0] and "note" not in w[0]


def test_un_role_par_defaut_en_lecture_seule_est_silencieux():
    raw = {**SANS_ROLES, "roles": {
        "admin": {},
        "viewer": {"tables": {"profiles": {"set": {}, "add": []},
                              "projects": {"set": {}, "add": []}}},
    }, "default_role": "viewer"}
    assert G.sensibles(_m(raw)) == []


def test_un_role_par_defaut_qui_herite_des_ecritures_est_averti():
    """Une clé absente hérite du manifeste : `true` ouvre ses écritures."""
    raw = {**SANS_ROLES, "roles": {"admin": {}, "user": {"tables": {"user_roles": True}}},
           "default_role": "user"}
    w = G.sensibles(_m(raw))
    assert len(w) == 1 and "“user_roles”" in w[0] and "`user`" in w[0]


def test_un_add_sans_perimetre_par_un_autre_role():
    raw = {"tables": {"sessions": {"table": "5", "fields": ["user_id", "nonce"],
                                   "add": ["user_id", "nonce"]}},
           "roles": {"viewer": {"tables": {"sessions": {"add": []}},
                                "rows": {"sessions": {"user_id": "$share"}}},
                     "member": {"tables": {"sessions": True}}},
           "default_role": "viewer"}
    w = G.sensibles(_m(raw))
    assert len(w) == 1 and "`member`" in w[0] and "“sessions”" in w[0]
    raw["roles"]["member"]["rows"] = {"sessions": {"user_id": "$share"}}
    assert G.sensibles(_m(raw)) == []


def test_l_app_ouverte_sans_roles():
    m = _m(SANS_ROLES)
    assert G.sans_roles(m, partagee=False, pretee=False) == []
    assert len(G.sans_roles(m, partagee=True, pretee=False)) == 1
    assert "act_as" in G.sans_roles(m, partagee=False, pretee=True)[0]
    assert G.sans_roles(_m({"tables": {"notes": {"table": "1"}}}), True, True) == []
    roles = _m({**SANS_ROLES, "roles": {"v": {"tables": {}}}, "default_role": "v"})
    assert G.sans_roles(roles, True, True) == []


def test_supprimer_est_une_ecriture():
    """`remove: true` écrit le tableau (comme `update` et `upsert`, qui passent par `set`
    et `add`) : il compte pour l'app ouverte sans rôles et pour le rôle par défaut."""
    seul = _m({"tables": {"notes": {"table": "1", "fields": ["body"], "remove": True}}})
    assert G.ecrit(seul)
    w = G.sans_roles(seul, partagee=True, pretee=False)
    assert len(w) == 1 and "notes" in w[0]
    sessions = _m({"tables": {"sessions": {"table": "5", "fields": ["user_id"],
                                           "remove": True}}})
    w = G.sensibles(sessions)
    assert len(w) == 1 and "“sessions”" in w[0] and "scope its rows" not in w[0]
    lecture = _m({"tables": {"sessions": {"table": "5", "fields": ["user_id"]}}})
    assert not G.ecrit(lecture) and G.sensibles(lecture) == []
