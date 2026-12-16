"""Le ZIP de l'arbre et les bornes de l'import (`scripts/vers_oto_core/zip_arbre.py`, `__main__.py`)."""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from scripts.vers_oto_core import zip_arbre
from scripts.vers_oto_core.__main__ import main
from scripts.vers_oto_core.correspondance import Entree
from scripts.vers_oto_core.rapport import Rapport


def test_zip_deterministe_et_trie():
    entrees = [Entree("b.md", "deux"), Entree("a/c.csv", "x;y\r\n1;2\r\n"), Entree("a.md", "un")]
    premier, second = Rapport(), Rapport()
    octets = zip_arbre.ecrire_zip(entrees, premier)
    assert octets == zip_arbre.ecrire_zip(list(reversed(entrees)), second)
    with zipfile.ZipFile(io.BytesIO(octets)) as archive:
        assert archive.namelist() == ["a.md", "a/c.csv", "b.md"]
        assert archive.read("a/c.csv").decode() == "x;y\r\n1;2\r\n"
    assert premier.zip["entrees"] == 3 and premier.bloquants == []


def test_entree_en_double_leve():
    with pytest.raises(ValueError):
        zip_arbre.ecrire_zip([Entree("a.md", "1"), Entree("a.md", "2")], Rapport())


def test_borne_de_noeuds_bloquante(monkeypatch):
    monkeypatch.setattr(zip_arbre, "NOEUDS_MAX", 1)
    rapport = Rapport()
    zip_arbre.ecrire_zip([Entree("a.md", "1"), Entree("b.md", "2")], rapport)
    assert rapport.bloquants == [{"motif": "trop_de_noeuds", "noeuds": 2, "maximum": 1}]


def test_cli_sur_un_instantane(tmp_path, capsys):
    source = tmp_path / "source"
    source.mkdir()
    for nom, contenu in {
        "projet.json": {"id": 3, "name": "Exemple", "brief_md": "", "url": "https://t.test/projects/3", "links": []},
        "docs-travail.json": {"docs": [{"id": 1, "title": "Page", "body_md": "Texte"}]},
        "files.json": {"files": []},
    }.items():
        (source / nom).write_text(json.dumps(contenu), encoding="utf-8")
    sortie, rapport = tmp_path / "arbre.zip", tmp_path / "rapport.json"
    assert main(["--instantane", str(source), "--sortie", str(sortie), "--rapport", str(rapport)]) == 0
    with zipfile.ZipFile(sortie) as archive:
        assert archive.namelist() == ["exemple.md", "exemple/page.md"]
    lu = json.loads(rapport.read_text(encoding="utf-8"))
    assert lu["comptes"]["noeud"] == 2 and "Texte" not in rapport.read_text(encoding="utf-8")
    assert "Nœuds : 2" in capsys.readouterr().out


def test_cli_source_incomplete_sort_en_2(tmp_path):
    assert main(["--instantane", str(tmp_path), "--sortie", str(tmp_path / "a.zip")]) == 2
    assert not (tmp_path / "a.zip").exists()
