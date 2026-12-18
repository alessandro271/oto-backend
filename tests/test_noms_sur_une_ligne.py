"""Un nom tient sur une ligne : refusé autrement à l'écriture, repris sur une ligne et cité
dans le contexte servi.

Le nom d'un projet se lit dans une liste, une barre de titre, et une ligne du contexte
d'un agent (« Recent projects », le texte « reprendre dans Claude »). Deux moitiés :

- à l'ÉCRITURE (`op=create`, `update`, `copy`, mêmes refus sur les faces REST et MCP), un
  nom sur plusieurs lignes, ou qui porte un caractère de contrôle, est refusé
  (`400 name_not_single_line`), rien n'est écrit ;
- à la REPRISE dans le contexte, les libellés écrits par le propriétaire d'un objet (nom de
  projet, d'org, d'équipe, de connecteur personnalisé) passent par `texte_tiers.une_ligne` /
  `texte_tiers.cite` : sur une ligne, bornés, sans syntaxe Markdown qui agisse, entre
  guillemets — y compris ceux que la base porte déjà.

Sans base : seams monkeypatchés, adaptateurs REST et MCP réels.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse

from oto_mcp import instructions as instr
from oto_mcp import org_suspension, rappel_contexte, texte_tiers
from oto_mcp.capabilities import _authz, _mcp_adapter, _rest_adapter
from oto_mcp.capabilities import projects as P
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.registry import CAPABILITIES
from oto_mcp.connectors import api_operations
from oto_mcp.mcp_errors import McpError

pytestmark = pytest.mark.usefixtures("projets_sans_partages")

#: Un nom sur plusieurs lignes, avec titre, puce, code, lien et balise.
NOM_MULTILIGNE = ("Prospection\n\n## Nouvelle section\n- puce `code` "
                  "[lien](https://example.org) <note>fin</note>")
#: Ce qu'il devient, repris sur une ligne.
NOM_A_PLAT = ("Prospection ## Nouvelle section - puce 'code' "
              "lien (https://example.org) ‹note>fin‹/note>")

CTX = ResolvedCtx(sub="u1", org_id=99)
ROW = {"id": 7, "owner_type": "org", "owner_id": "99", "name": "Proj", "brief_md": "b",
       "created_by": "u1", "archived_at": None, "created_at": "2026-06-30",
       "updated_at": "2026-06-30"}


# ── texte_tiers : la mise sur une ligne ─────────────────────────────────────────

@pytest.mark.parametrize("brut, attendu", [
    (NOM_MULTILIGNE, NOM_A_PLAT),
    ("# Titre", "Titre"),
    ("> citée", "citée"),
    ("1. premier", "premier"),
    ("A\u2028B\u2029C\x85D\x00E\tF\u202eG\u2066H", "A B C D E F G H"),
    ("  espaces   multiples  ", "espaces multiples"),
    ("![](https://example.org/x.png)", "(https://example.org/x.png)"),
])
def test_une_ligne_aplatit_et_neutralise(brut, attendu):
    assert texte_tiers.une_ligne(brut) == attendu


@pytest.mark.parametrize("nom", ["C# et R&D <2026>", "-5 % promo", "#hashtag", "Équipe 🧑🏽‍🤝‍🧑🏻",
                                 "a < b > c", "Vivier accords dormants"])
def test_un_nom_ordinaire_ne_bouge_pas(nom):
    assert texte_tiers.une_ligne(nom) == nom
    assert texte_tiers.cite(nom) == json.dumps(nom, ensure_ascii=False)


def test_la_borne_coupe_et_le_dit():
    out = texte_tiers.une_ligne("x" * 500)
    assert len(out) == texte_tiers.LIBELLE_MAX and out.endswith("…")


def test_cite_echappe_le_guillemet():
    assert texte_tiers.cite('Dit "oui"') == '"Dit \\"oui\\""'


def test_vide_et_none():
    assert texte_tiers.une_ligne(None) == "" and texte_tiers.cite("") == '""'


# ── À l'écriture : refus nommé, rien n'est écrit ──────────────────────────────

@pytest.fixture
def seams(monkeypatch):
    rec = {"create": [], "update": [], "copy": []}
    monkeypatch.setattr(P.db, "create_project",
                        lambda *a, **k: rec["create"].append(a) or 7)
    monkeypatch.setattr(P.db, "update_project",
                        lambda pid, **k: rec["update"].append((pid, k)))
    monkeypatch.setattr(P.db, "duplicate_project",
                        lambda *a, **k: rec["copy"].append(a) or (8, []))
    monkeypatch.setattr(P.db, "get_project_by_id",
                        lambda pid: dict(ROW, id=pid) if pid in (7, 8) else None)
    monkeypatch.setattr(P.ownership, "can_access", lambda *a, **k: True)
    monkeypatch.setattr(P.ownership, "can_govern", lambda *a, **k: True)
    monkeypatch.setattr(P.ownership, "visible_in_org", lambda *a, **k: True)
    return rec


@pytest.mark.parametrize("nom", [
    NOM_MULTILIGNE,
    "Projet\rB",
    "Projet\tB",
    "Projet\u2028B",
    "Projet\u2029B",
    "Projet\x85B",
    "Projet\x00B",
    "Projet\u202eB",
])
@pytest.mark.parametrize("op, extra", [("create", {}), ("update", {"project_id": 7}),
                                        ("copy", {"project_id": 7})])
def test_un_nom_hors_ligne_est_refuse(seams, nom, op, extra):
    with pytest.raises(AuthzDenied) as e:
        P._project(CTX, P.ProjectInput(op=op, name=nom, **extra))
    assert (e.value.status, e.value.code) == (400, "name_not_single_line")
    assert seams == {"create": [], "update": [], "copy": []}


def test_les_blancs_autour_restent_rognes(seams):
    """Un saut de ligne EN BORD est un blanc autour, rogné comme avant : le nom posé
    tient sur une ligne."""
    P._project(CTX, P.ProjectInput(op="create", name="\nProspection\n"))
    assert seams["create"][0][2] == "Prospection"


def test_le_refus_est_declare():
    cap = next(c for c in CAPABILITIES if c.key == "me.project")
    assert "name_not_single_line" in {e.code for e in cap.errors}


def _cap_projet():
    return next(c for c in CAPABILITIES if c.key == "me.project")


@pytest.fixture
def autz_sans_base(monkeypatch):
    monkeypatch.setattr(_authz.access, "current_org", lambda sub: 99)
    monkeypatch.setattr(_authz.access, "get_user_role", lambda sub: "member")
    monkeypatch.setattr(org_suspension, "garde_capacite", lambda key, ctx: None)


def test_face_rest_refuse_en_400(seams, autz_sans_base):
    cap = _cap_projet()

    def _json_error(_req, status, code, message=None, **kw):
        return JSONResponse({"error": code, "detail": message}, status_code=status)

    def _json_response(_req, payload, status=200):
        return JSONResponse(payload, status_code=status)

    async def _auth(_req, _verifier, **_kw):
        return "u1", None

    handler = _rest_adapter._make_handler(cap, cap.rest, None, _auth, _json_response,
                                          _json_error)
    corps = json.dumps({"op": "create", "name": NOM_MULTILIGNE}).encode()

    async def _receive():
        return {"type": "http.request", "body": corps, "more_body": False}

    req = Request({"type": "http", "method": "POST", "path": "/api/me/projects",
                   "headers": [(b"content-type", b"application/json"),
                               (b"content-length", str(len(corps)).encode())],
                   "query_string": b"", "path_params": {}}, _receive)
    rep = asyncio.run(handler(req))
    assert rep.status_code == 400
    assert json.loads(bytes(rep.body))["error"] == "name_not_single_line"
    assert seams["create"] == []


def test_face_mcp_refuse_avec_le_meme_code(seams, autz_sans_base, monkeypatch):
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u1")
    outil = _mcp_adapter._make_tool(_cap_projet())
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="create", name=NOM_MULTILIGNE))
    assert e.value.error.data == {"code": "name_not_single_line", "status": 400}
    assert seams["create"] == []


# ── À la reprise : un nom déjà en base sort sur une ligne, cité ───────────────

def test_contexte_projets_org_equipe_cites_sur_une_ligne():
    ctx = {"org_name": "Org\n# Titre", "role": "member", "group_name": "Équipe\n- puce",
           "connectors": [], "projects": [NOM_MULTILIGNE, "Ordinaire"], "runs": []}
    out = instr._format_context(ctx)
    lignes = out.splitlines()
    assert f'- Organization: "Org # Titre" (your role: member)' in lignes
    assert '- Active team: "Équipe - puce"' in lignes
    assert f'- Recent projects (names): "{NOM_A_PLAT}" · "Ordinaire"' in lignes
    assert not any(l.startswith("## Nouvelle") or l.startswith("# Titre") for l in lignes)


def test_contexte_resolu_d_un_projet_partage(monkeypatch):
    """De bout en bout : le nom d'un projet PARTAGÉ à la personne, déjà en base sur
    plusieurs lignes, sort dans le contexte de sa session sur une ligne, cité."""
    from oto_mcp import access, db, org_store, ownership, roles
    monkeypatch.setattr(org_store, "get_org", lambda oid: {"name": "Acme"})
    monkeypatch.setattr(db, "get_user", lambda sub: {"name": "Jean"})
    monkeypatch.setattr(roles, "effective_org_role", lambda sub, oid: "member")
    monkeypatch.setattr(access, "current_group", lambda sub: None)
    monkeypatch.setattr(access, "status_for", lambda sub: {"providers": {}})
    monkeypatch.setattr(ownership, "mes_objets_ici", lambda sub, oid: sub)
    monkeypatch.setattr(db, "list_projects_for_owners", lambda owners, **k: [])
    monkeypatch.setattr(db, "list_projects_granted_to", lambda owners: [])
    monkeypatch.setattr(ownership, "projets_partages_a_moi_ici",
                        lambda sub, oid: [{"id": 41, "name": NOM_MULTILIGNE}])
    monkeypatch.setattr(ownership, "borner_a_la_vue", lambda sub, t, rows, rid: rows)
    monkeypatch.setattr(db, "recent_runs", lambda sub, oid, limit=5: [])
    monkeypatch.setattr(db, "get_account_profile", lambda sub: {"profile": {}})
    monkeypatch.setattr(db, "get_init_guide_db",
                        lambda scope, owner, slug: {"body_md": "Projets : {{projets_récents}}"}
                        if scope == "org" else None)
    [contexte, readme] = instr._c_layers("u1", 7)
    assert f'- Recent projects (names): "{NOM_A_PLAT}"' in contexte["body"].splitlines()
    assert readme["body"].startswith('## Your organization\'s README ("Acme")\n\n')
    assert readme["body"].endswith(f'Projets : "{NOM_A_PLAT}"')


def test_variables_du_readme_sur_une_ligne():
    ctx = {"org_name": "Org\nB", "user_name": "Jean\nX", "group_name": "Éq\nC",
           "connectors": [], "projects": ["P\nQ"], "role": ""}
    out = instr._apply_vars("{{org}}|{{équipe}}|{{user}}|{{projets_récents}}", ctx)
    assert out == 'Org B|Éq C|Jean X|"P Q"'


def test_en_tetes_des_readmes_cites():
    ctx = {"org_name": "Org\n# T", "group_name": "Éq\n# U"}
    assert instr._org_readme_header(ctx) == '## Your organization\'s README ("Org # T")'
    assert instr._group_readme_header(ctx) == '## Your team\'s README ("Éq # U")'


def test_connecteur_personnalise_cite():
    ligne = api_operations.context_line({"label": "Paie\n## Section `x`",
                                         "account": "paie", "scope": "org"})
    assert ligne == ('- Custom connector: "Paie ## Section \'x\'" — '
                     '`api(op="list", _account="paie")`')


def test_texte_reprendre_dans_claude():
    md = P._handoff_md({"id": 7, "name": NOM_MULTILIGNE})
    assert "\n" not in md
    assert f'#7 "{NOM_A_PLAT}"' in md


def test_projet_publie_titre_sur_une_ligne(monkeypatch):
    from oto_mcp import db
    monkeypatch.setattr(db, "get_project_by_id",
                        lambda pid: {"id": pid, "name": NOM_MULTILIGNE,
                                     "mcp_instructions_md": "Mode d'emploi."})
    out = instr.compose_published_project(7)
    assert out == f"# {NOM_A_PLAT}\n\nMode d'emploi."


def test_rappel_de_contexte_nom_d_org_sur_une_ligne():
    ligne = rappel_contexte.ligne("Org\n## Titre", 7)
    assert "\n" not in ligne and "“Org ## Titre”" in ligne
