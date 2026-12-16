"""Lire un projet depuis un instantané ou la face REST (`scripts/vers_oto_core/lecture.py`)."""
from __future__ import annotations

import io
import json
import urllib.parse

import pytest

from scripts.vers_oto_core.lecture import LectureIncomplete, LectureInstantane, LectureRest, recoller


def _projet() -> dict:
    return {
        "id": 4, "name": "Projet Exemple", "brief_md": {"_hint": "…", "_chunks": ["Le ", "brief"]},
        "url": "https://tableau.exemple.test/projects/4",
        "links": [
            {"target_type": "tableau", "target_ref": "70", "datastore_id": 7, "datastore": "registre",
             "label": "Registre", "slot": "sortie", "cross_project": True},
            {"target_type": "tableau", "target_ref": "80", "label": "Disparu"},
            {"target_type": "procedure", "target_ref": "9", "cross_project": False},
            {"target_type": "connecteur", "target_ref": "exemple"},
        ],
        "audit": {"dead_links": []},
        "procedures": [{"ref": 9, "slug": "suivi", "title": "Suivi", "version": 2,
                        "body_md": {"_chunks": ["Corps ", "long"]}}],
    }


_SCHEMA = {"datastore": "registre", "schema": {"key": "code", "fields": [{"key": "code", "type": "text"}]}}
_DOCS = {"docs": [{"id": 1, "parent_id": None, "title": "Méthode", "kind": "doc", "position": 16,
                   "body_md": {"_chunks": ["a", "b"]}}]}
_FICHIERS = {"files": [{"id": 5, "filename": "piece.pdf", "mime": "application/pdf", "size_bytes": 10}]}


def _instantane(dossier, **sans):
    contenus = {"projet.json": _projet(), "docs-travail.json": _DOCS, "files.json": _FICHIERS,
                "schema-7.json": _SCHEMA, "rows-7.json": {"rows": [{"_id": "x", "code": "A"}]}}
    for nom, contenu in contenus.items():
        if nom not in sans.get("manque", ()):
            (dossier / nom).write_text(json.dumps(contenu), encoding="utf-8")
    return LectureInstantane(dossier)


def test_recoller_les_morceaux_en_profondeur():
    assert recoller({"a": [{"_chunks": ["x", "y"]}], "b": 1}) == {"a": ["xy"], "b": 1}


def test_instantane_ramene_au_modele(tmp_path):
    projet = _instantane(tmp_path).lire(4)
    assert (projet.brief, projet.hote, projet.pages[0].corps) == ("Le brief", "tableau.exemple.test", "ab")
    (tableau,) = projet.tableaux
    assert (tableau.ns_id, tableau.cle, tableau.libelle, tableau.partage) == (7, "code", "Registre", True)
    assert projet.procedures[0].corps == "Corps long" and projet.procedures[0].ref == "9"
    assert projet.liens_morts == ["tableau:80"] and projet.liens_sans_equivalent == ["connecteur:exemple"]
    assert projet.slots == {"sortie": ("tableau", 7)}


@pytest.mark.parametrize("manque", ["rows-7.json", "schema-7.json", "files.json"])
def test_instantane_incomplet_leve(tmp_path, manque):
    with pytest.raises(LectureIncomplete):
        _instantane(tmp_path, manque=(manque,)).lire(4)


def test_instantane_d_un_autre_projet_leve(tmp_path):
    with pytest.raises(LectureIncomplete):
        _instantane(tmp_path).lire(5)


class _Transport:
    """Une instance factice : rend la réponse d'une lecture et garde chaque requête vue."""

    def __init__(self):
        self.vues: list[tuple[str, str, dict | None]] = []

    def __call__(self, requete, timeout):
        url = urllib.parse.urlsplit(requete.full_url)
        corps = json.loads(requete.data) if requete.data else None
        self.vues.append((requete.get_method(), url.path, corps))
        assert requete.get_header("Authorization") == "Bearer jeton-de-test"
        assert requete.get_header("X-oto-org") == "2"
        if url.path == "/api/me/projects":
            reponse = _projet()
        elif url.path == "/api/me/docs":
            reponse = {"docs": [] if corps.get("kind") == "source" else _DOCS["docs"]}
        elif url.path.endswith("/files"):
            reponse = _FICHIERS
        elif url.path == "/api/resources":
            reponse = {"grants": [{"principal_type": "org", "principal_id": "99", "permission": "read"}]
                       if corps["resource_type"] == "project" else []}
        elif url.path.endswith("/schema"):
            reponse = _SCHEMA
        else:
            offset = int(urllib.parse.parse_qs(url.query)["offset"][0])
            reponse = {"rows": [{"_id": "x", "code": "A"}] if offset == 0 else [], "total": 1}
        return io.BytesIO(json.dumps(reponse).encode())


def test_rest_ne_fait_que_des_lectures():
    transport = _Transport()
    projet = LectureRest("https://instance.test/", 2, "jeton-de-test", ouvrir=transport).lire(4)
    assert [t.ns_id for t in projet.tableaux] == [7] and len(projet.tableaux[0].lignes) == 1
    assert projet.partages == [{"objet": "projet", "objet_id": 4, "vers": "org", "cible": "99", "droit": "read"}]
    assert {(c or {}).get("resource_type") for v, chemin, c in transport.vues if chemin == "/api/resources"} == {
        "project", "doc", "datastore_namespace"}
    assert {(verbe, (corps or {}).get("op")) for verbe, _, corps in transport.vues} <= {
        ("POST", "get"), ("POST", "list"), ("GET", None)}


def test_rest_refuse_une_ecriture_avant_toute_requete():
    transport = _Transport()
    source = LectureRest("https://instance.test", 2, "jeton-de-test", ouvrir=transport)
    with pytest.raises(PermissionError):
        source._appel("POST", "/api/me/docs", corps={"op": "update", "doc_id": 1})
    with pytest.raises(PermissionError):
        source._appel("POST", "/api/datastores/7/rows", corps={"rows": []})
    assert transport.vues == []


def test_rest_exige_un_jeton():
    with pytest.raises(LectureIncomplete):
        LectureRest("https://instance.test", 2, "")


def test_une_page_rendue_deux_fois_n_est_prise_qu_une_fois(tmp_path):
    source = _instantane(tmp_path)
    (tmp_path / "docs-sources.json").write_text(json.dumps(_DOCS), encoding="utf-8")
    assert [p.id for p in source.lire(4).pages] == [1]


def test_liens_et_org_d_un_projet(tmp_path):
    projet = _projet() | {"owner_type": "user", "owner_id": "u1", "context_org_id": "2",
                          "audit": {"dead_links": [{"target_type": "procedure", "target_ref": "9"}]}}
    (tmp_path / "projet.json").write_text(json.dumps(projet), encoding="utf-8")
    liens = LectureInstantane(tmp_path).liens()
    assert (liens.projet_id, liens.org_id, liens.tableaux, liens.procedures) == (4, 2, [(7, "registre")], [])


def test_procedures_de_l_org_depuis_un_instantane(tmp_path):
    chemin = tmp_path / "procedures-org.json"
    chemin.write_text(json.dumps({"procedures": [
        {"id": 50, "slug": "veille", "title": "Veille", "version": 3, "body_md": {"_chunks": ["a", "b"]}}]}),
        encoding="utf-8")
    (procedure,) = LectureInstantane.procedures_org(chemin)
    assert (procedure.ref, procedure.corps, procedure.version) == ("50", "ab", 3)
    chemin.write_text(json.dumps({"procedures": [{"id": 51, "slug": "sans-corps"}]}), encoding="utf-8")
    with pytest.raises(LectureIncomplete):
        LectureInstantane.procedures_org(chemin)


@pytest.mark.parametrize("verbe,chemin,corps", [
    ("PUT", "/api/me/instructions/veille", {"body_md": "x"}),
    ("DELETE", "/api/me/projects/4/files/5", None),
    ("POST", "/api/me/projects/4/files/5/public", {}),
    ("POST", "/api/me/projects", {"op": "update", "project_id": 4}),
    ("GET", "/api/me/instructions/../admin", None),
])
def test_rest_refuse_toute_ecriture_des_nouvelles_routes(verbe, chemin, corps):
    transport = _Transport()
    with pytest.raises(PermissionError):
        LectureRest("https://instance.test", 2, "jeton-de-test", ouvrir=transport)._appel(verbe, chemin, corps=corps)
    assert transport.vues == []


def test_partages_sortants_en_identifiants(tmp_path):
    source = _instantane(tmp_path)
    assert source.lire(4).partages_lus is False
    (tmp_path / "ressources.json").write_text(json.dumps({
        "project:4": {"grants": [{"principal_type": "user", "principal_id": "s1", "email": "x@y.test", "role": "viewer"},
                                 {"principal_type": "group", "principal_id": "8", "expired": True}]},
        "doc:1": {"grants": [{"principal_type": None, "principal_id": None, "pending": True, "email": "z@y.test"}]},
    }), encoding="utf-8")
    projet = json.loads((tmp_path / "projet.json").read_text(encoding="utf-8")) | {"mcp_access": "secret"}
    (tmp_path / "projet.json").write_text(json.dumps(projet), encoding="utf-8")
    docs = {"docs": [_DOCS["docs"][0] | {"public": True}]}
    (tmp_path / "docs-travail.json").write_text(json.dumps(docs), encoding="utf-8")
    lu = source.lire(4)
    assert lu.partages_lus and lu.partages == [
        {"objet": "projet", "objet_id": 4, "vers": "public", "cible": "secret"},
        {"objet": "page", "objet_id": 1, "vers": "public", "cible": None},
        {"objet": "page", "objet_id": 1, "vers": "invitation", "cible": None, "droit": None},
        {"objet": "projet", "objet_id": 4, "vers": "personne", "cible": "s1", "droit": "viewer"},
    ]
    assert "@" not in json.dumps(lu.partages)


def test_un_tableau_exclu_n_est_jamais_lu(tmp_path):
    source = _instantane(tmp_path, manque=("rows-7.json", "schema-7.json"))
    projet = source.lire(4, lambda ns, nom: nom == "registre")
    assert projet.tableaux == [] and projet.tableaux_exclus == [7] and projet.slots == {}


def test_rest_lit_une_procedure_par_son_id():
    class _Guide(_Transport):
        def __call__(self, requete, timeout):
            self.vues.append((requete.get_method(), urllib.parse.urlsplit(requete.full_url).path, None))
            return io.BytesIO(json.dumps({"guide_id": 1246, "slug": "socle", "title": "Socle", "version": 2,
                                          "body_md": "Corps."}).encode())
    transport = _Guide()
    procedure = LectureRest("https://instance.test", 2, "jeton-de-test", ouvrir=transport).procedure_par_id(1246)
    assert (procedure.ref, procedure.corps) == ("1246", "Corps.")
    assert transport.vues == [("GET", "/api/me/guides/1246", None)]
