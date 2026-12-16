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
