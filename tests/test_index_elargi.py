"""L'index sémantique élargi (12/12/2026) — procédures, fichiers, sources brutes, note
personnelle et fiche profil — sur une VRAIE base (`live`), par le worker servi
(`embed_worker._tour`, fournisseur doublé) et la recherche servie (`search.search`,
`me.search`).

Ce que ces bancs tiennent :
- les nouvelles sortes passent par la MÊME file (plafond du jour, premier morceau seul) ;
- un fichier n'entre dans la file qu'à une extraction réussie — aucun rattrapage ;
- la note et la fiche ne se trouvent que par leur PROPRIÉTAIRE : ni un autre membre, ni
  un admin d'org, ni un admin de plateforme, au lexical comme au sémantique, même avec
  un vecteur de requête identique au vecteur stocké.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from oto_mcp import db, embed_worker as W, embeddings as E, guide_store, org_store
from oto_mcp import search as S
from oto_mcp.capabilities import search as CAP
from oto_mcp.capabilities._types import ResolvedCtx
from oto_mcp.org_store import instructions as I

from test_embed_worker import Fournisseur

psycopg = pytest.importorskip("psycopg")

_S = uuid.uuid4().hex[:8]
MOT = f"secret{_S}"
# Le mot que portent SEULES la note et la fiche de MOI.
INTIME = f"intime{_S}"
MOI, COLLEGUE, ADMIN_ORG, ADMIN_PLATEFORME = (
    f"u-elargi-moi-{_S}", f"u-elargi-collegue-{_S}", f"u-elargi-admin-{_S}",
    f"u-elargi-super-{_S}")
# Le vecteur que le fournisseur doublé rend pour TOUT texte : une requête qui le porte
# est à distance 0 de chaque vecteur stocké — le pire cas pour une fuite.
VEC = [0.01] * E.DIM


@pytest.fixture(scope="module")
def monde(live):
    for sub in (MOI, COLLEGUE, ADMIN_ORG, ADMIN_PLATEFORME):
        db.upsert_user(sub, email=f"{sub}@exemple.test", name=sub)
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE users SET role = 'super_admin' WHERE sub = %s",
                     (ADMIN_PLATEFORME,))
    org = org_store.create_org(f"Org {_S}", created_by=ADMIN_ORG)
    org_store.add_org_member(org, ADMIN_ORG, "org_admin")
    for sub in (MOI, COLLEGUE, ADMIN_PLATEFORME):
        org_store.add_org_member(org, sub)
    guide_store.set_init_guide("user", MOI, f"Ma note : {INTIME} est mon client clé.",
                               edited_by=MOI)
    db.update_account_profile(MOI, {"role": f"Directeur {INTIME}"})
    return {"org": org}


@pytest.fixture
def worker(monde, monkeypatch):
    f = Fournisseur()
    monkeypatch.setattr(W.embeddings, "embed_requete", f)
    monkeypatch.delenv("OTO_EMBED_PLAFOND_TOKENS_JOUR", raising=False)
    monkeypatch.setenv("OTO_EMBED_STABILITE_S", "0")
    monkeypatch.setattr(W, "_alerter_equipe", lambda c, p: None)
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("DELETE FROM embed_consommation")
    return f


def _vider_la_file():
    for _ in range(50):
        b = W._tour()
        if not (b.indexees or b.inchangees or b.en_echec):
            return b
    raise AssertionError("la file ne se vide pas")


# ══ le worker ═════════════════════════════════════════════════════════════════

def test_les_nouvelles_sortes_passent_par_la_file(monde, worker):
    pid = int(db.create_project("org", str(monde["org"]), f"Projet {_S}", created_by=MOI))
    I.set_instruction("org", monde["org"], f"proc-{_S}", "Corps " + "p " * 9000,
                      title=f"Procédure {MOT}", set_by=MOI)
    _vider_la_file()
    proc = I.get_instruction("org", monde["org"], f"proc-{_S}")
    assert db.get_aux_embedding_sha(db.PROCEDURE_KIND, int(proc["id"])) is not None
    assert db.get_profile_embedding_sha(MOI) is not None
    # Premier morceau seul : aucune requête au-delà de la borne d'un morceau, et la
    # procédure de 18 000 octets n'a payé qu'UN morceau.
    assert all(len(t.encode()) <= E.MAX_OCTETS_MORCEAU for t in worker.textes())
    assert sum(1 for t in worker.textes() if MOT in t and "Procédure" in t) == 1
    # Ré-écrite à l'identique : rien ne se repaie.
    payes = len(worker.requetes)
    I.set_instruction("org", monde["org"], f"proc-{_S}", "Corps " + "p " * 9000,
                      title=f"Procédure {MOT}", set_by=MOI)
    _vider_la_file()
    assert len(worker.requetes) == payes
    del pid


def test_un_fichier_n_entre_dans_la_file_qu_a_l_extraction_reussie(monde, worker):
    from oto_mcp.db._conn import _connect
    pid = int(db.create_project("org", str(monde["org"]), f"Fichiers {_S}", created_by=MOI))
    with _connect() as conn:
        fids = [conn.execute(
            "INSERT INTO project_files (project_id, filename, s3_key) "
            "VALUES (%s, %s, %s) RETURNING id",
            (pid, f"f{i}-{_S}.pdf", f"k/{_S}/{i}")).fetchone()["id"] for i in range(2)]
    db.save_extracted_text(fids[0], status="ok", text=f"Contrat {MOT}\n\n" + "c " * 20000)
    db.save_extracted_text(fids[1], status="encrypted")
    _vider_la_file()
    assert db.get_aux_embedding_sha(db.FILE_KIND, fids[0]) is not None
    assert db.get_aux_embedding_sha(db.FILE_KIND, fids[1]) is None
    hits = db.search_files_semantic(E.to_pg(VEC), [pid])
    assert [h["id"] for h in hits] == [fids[0]]


def test_le_plafond_du_jour_tient_pour_les_nouvelles_sortes(monde, worker, monkeypatch):
    monkeypatch.setenv("OTO_EMBED_PLAFOND_TOKENS_JOUR", "10")
    I.set_instruction("org", monde["org"], f"plafond-{_S}", "x " * 100, set_by=MOI)
    b = W._tour()
    assert b.arret == "plafond journalier atteint"
    proc = I.get_instruction("org", monde["org"], f"plafond-{_S}")
    assert db.get_aux_embedding_sha(db.PROCEDURE_KIND, int(proc["id"])) is None


# ══ la recherche : procédures et sources brutes au sémantique ═════════════════

def test_procedure_et_source_trouvees_par_le_sens(monde, worker):
    pid = int(db.create_project("org", str(monde["org"]), f"Sources {_S}", created_by=MOI))
    sid = db.create_doc(pid, "Appel client", body_md="transcription sans le mot",
                        kind="source", created_by=MOI)
    I.set_instruction("org", monde["org"], f"sens-{_S}", "aucun mot commun",
                      title="Relance", set_by=MOI)
    _vider_la_file()
    out = S.search(MOI, monde["org"], "zqxw", query_embedding=VEC,
                   kinds=["procedure", "source"], limit=50)
    par_genre = {(h["kind"], str(h["ref"])) for h in out["hits"]
                 if h["matched_by"] == "semantic"}
    assert ("procedure", f"sens-{_S}") in par_genre
    assert ("source", str(sid)) in par_genre


# ══ note et fiche : à leur propriétaire seul ═══════════════════════════════════

def _a_moi(out) -> set:
    return {(h["kind"], str(h["ref"])) for h in out["hits"]
            if h["kind"] == "profil" or (h["kind"] == "guide"
                                         and h["ref"].get("scope") == "user")}


_NOTE = ("guide", str({"scope": "user", "slug": "readme", "delivery": "init"}))
_FICHE = ("profil", "me")


def test_la_proprietaire_trouve_sa_note_et_sa_fiche(monde, worker):
    _vider_la_file()
    lexical = S.search(MOI, monde["org"], INTIME)
    assert {_NOTE, _FICHE} <= _a_moi(lexical)
    semantique = S.search(MOI, monde["org"], "zqxw", query_embedding=VEC)
    assert {_NOTE, _FICHE} <= _a_moi(semantique)
    # Par la capacité servie (face MCP) aussi.
    ctx = ResolvedCtx(sub=MOI, org_id=monde["org"], channel="mcp")
    out = asyncio.run(CAP._search(ctx, CAP.SearchInput(q=INTIME)))
    assert {_NOTE, _FICHE} <= _a_moi(out)


@pytest.mark.parametrize("autre", [COLLEGUE, ADMIN_ORG, ADMIN_PLATEFORME],
                         ids=["membre", "admin_org", "admin_plateforme"])
def test_personne_d_autre_ne_les_trouve(monde, worker, autre):
    _vider_la_file()
    for q, vec in ((INTIME, None), ("zqxw", VEC), (INTIME, VEC)):
        out = S.search(autre, monde["org"], q, query_embedding=vec, limit=50)
        assert not _a_moi(out), (autre, q)
        assert INTIME not in str(out["hits"])
    # Et au grain SQL, sans orchestrateur : le prédicat de propriété y est.
    assert db.search_note_fts(INTIME, autre) == []
    assert db.search_note_semantic(E.to_pg(VEC), autre) == []
    assert db.search_profile_fts(INTIME, autre) == []
    assert db.search_profile_semantic(E.to_pg(VEC), autre) == []
    # Ni par les guides : la note n'est pas une couche on-demand.
    assert not [r for r in db.search_guides_fts(INTIME, monde["org"], autre)
                if r["owner_id"] == MOI]
    assert not [r for r in db.search_guides_semantic(E.to_pg(VEC), monde["org"], autre)
                if r["owner_id"] == MOI]


def test_ni_dans_une_recherche_bornee_a_un_projet(monde, worker):
    pid = int(db.create_project("user", MOI, f"Mien {_S}", created_by=MOI))
    out = S.search(MOI, monde["org"], INTIME, scope="project", project_id=pid,
                   query_embedding=VEC)
    assert not _a_moi(out)

