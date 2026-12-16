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
        "projet.json": {"id": 3, "name": "Exemple", "brief_md": "", "url": "https://t.test/projects/3", "links": [],
                        "owner_type": "org", "owner_id": 2},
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


def _projet_instantane(dossier, pid, nom, org, liens=(), docs=()):
    dossier.mkdir()
    for fichier, contenu in {
        "projet.json": {"id": pid, "name": nom, "brief_md": "", "url": f"https://t.test/projects/{pid}",
                        "owner_type": "org", "owner_id": org, "links": list(liens), "procedures": []},
        "docs-travail.json": {"docs": list(docs)},
        "files.json": {"files": []},
        "schema-7.json": {"schema": {"key": "code", "fields": [{"key": "code", "type": "text"}]}},
        "rows-7.json": {"rows": [{"_id": "x", "code": "A"}]},
    }.items():
        (dossier / fichier).write_text(json.dumps(contenu), encoding="utf-8")
    return dossier


def test_cli_un_espace_d_une_repartition(tmp_path):
    lien = {"target_type": "tableau", "target_ref": "70", "datastore_id": 7, "datastore": "registre", "label": "Registre"}
    a = _projet_instantane(tmp_path / "a", 1, "Alpha", 2, [lien])
    b = _projet_instantane(tmp_path / "b", 2, "Beta", 2, [lien], [{"id": 9, "title": "Page", "body_md": "x"}])
    c = _projet_instantane(tmp_path / "c", 3, "Autre org", 106)
    procedures = tmp_path / "procedures-org.json"
    procedures.write_text(json.dumps({"procedures": [
        {"id": 50, "slug": "veille", "title": "Veille", "body_md": "Corps."},
        {"id": 60, "slug": "socle-equipe", "title": "Socle", "body_md": "Équipe."}]}), encoding="utf-8")
    repartition = tmp_path / "repartition.json"
    repartition.write_text(json.dumps({"espaces": {"un": [1], "deux": [2, 3]}, "procedures_non_liees": "deux",
                                       "procedures_par_id": {"deux": [60]}}), encoding="utf-8")
    sortie, rapport = tmp_path / "deux.zip", tmp_path / "deux.json"
    code = main(["--instantane", str(a), "--instantane", str(b), "--instantane", str(c), "--org", "2",
                 "--repartition", str(repartition), "--espace", "deux", "--procedures-org", str(procedures),
                 "--sortie", str(sortie), "--rapport", str(rapport)])
    assert code == 0
    with zipfile.ZipFile(sortie) as archive:
        noms = archive.namelist()
        assert "beta/tableaux.md" in noms and not any(n.endswith(".csv") for n in noms)
        assert "posé dans l'espace « un »" in archive.read("beta/tableaux.md").decode()
        assert "procedures/veille.md" in noms and not any(n.startswith("autre_org") for n in noms)
        assert "procedures/socle_equipe.md" in noms
    lu = json.loads(rapport.read_text(encoding="utf-8"))
    assert lu["espace"] == "deux" and lu["projets"] == [2]
    assert {"motif": "projet_autre_org", "projet": 3, "org": 106} in lu["laisses"]
    assert any(x["motif"] == "partage_entre_espaces" and x["espace_hote"] == "un" for x in lu["laisses"])


def test_cli_repartition_sans_espace_refusee(tmp_path):
    with pytest.raises(SystemExit):
        main(["--instantane", str(tmp_path), "--repartition", str(tmp_path / "r.json"), "--sortie", "x.zip"])


def test_cli_tableau_exclu_par_motif_jamais_lu(tmp_path):
    lien = {"target_type": "tableau", "target_ref": "70", "datastore_id": 7, "datastore": "archive-x", "label": "X"}
    a = _projet_instantane(tmp_path / "a", 1, "Alpha", 2, [lien])
    for nom in ("rows-7.json", "schema-7.json"):
        (a / nom).unlink()
    repartition = tmp_path / "repartition.json"
    repartition.write_text(json.dumps({"espaces": {"un": [1]}, "motifs_tableaux_exclus": ["archive-*"]}),
                           encoding="utf-8")
    rapport = tmp_path / "r.json"
    assert main(["--instantane", str(a), "--repartition", str(repartition), "--espace", "un",
                 "--sortie", str(tmp_path / "un.zip"), "--rapport", str(rapport)]) == 0
    assert {"motif": "tableau_exclu", "projet": 1, "tableau": 7} in json.loads(rapport.read_text())["laisses"]
