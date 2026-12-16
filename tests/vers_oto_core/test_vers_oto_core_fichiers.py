"""Les fichiers bruts préparés dans un dossier local, sans rien déposer (`fichiers.py`)."""
from __future__ import annotations

import io
import urllib.error

import pytest

from scripts.vers_oto_core.correspondance import FichierPrevu
from scripts.vers_oto_core.fichiers import preparer
from scripts.vers_oto_core.modele import Fichier
from scripts.vers_oto_core.rapport import Rapport


def _prevu(fid, taille, nom=None):
    return FichierPrevu(1, Fichier(fid, f"f{fid}.pdf", "application/pdf", taille, None, None),
                        f"1-projet-exemple/{nom or f'f{fid}.pdf'}")


class _Stockage:
    def __init__(self, contenus):
        self.contenus, self.vues = contenus, []

    def __call__(self, requete, timeout):
        self.vues.append(requete)
        assert requete.get_header("Authorization") is None
        corps = self.contenus[requete.full_url]
        if isinstance(corps, int):
            raise urllib.error.HTTPError(requete.full_url, corps, "refus", {}, None)
        return io.BytesIO(corps)


def test_preparer_range_compte_et_reprend(tmp_path):
    stockage = _Stockage({"https://s.test/1": b"abc", "https://s.test/2": b"toolong", "https://s.test/3": 403})
    adresses = {1: "https://s.test/1", 2: "https://s.test/2", 3: "https://s.test/3", 4: None, 5: "http://s.test/5"}
    prevus = [_prevu(1, 3), _prevu(2, 2), _prevu(3, 1), _prevu(4, 1), _prevu(5, 1)]
    rapport = Rapport()
    dossier = tmp_path / "fichiers"
    preparer(prevus, dossier, lambda p, f: adresses[f], rapport, ouvrir=stockage)
    assert (dossier / "1-projet-exemple" / "f1.pdf").read_bytes() == b"abc"
    assert not (dossier / "1-projet-exemple" / "f2.pdf").exists()
    assert sorted(p.name for p in (dossier / "1-projet-exemple").iterdir()) == ["f1.pdf"]
    assert [b["motif"] for b in rapport.bloquants] == [
        "fichier_taille_differente", "fichier_non_telecharge", "fichier_sans_adresse", "fichier_adresse_non_https"]
    assert rapport.fichiers == {"prevus": 5, "telecharges": 1, "deja_la": 0, "echecs": 4, "octets": 3,
                                "octets_attendus": 8}
    assert (tmp_path / "fichiers.manifeste.tsv").read_text(encoding="utf-8").splitlines()[0] == "1-projet-exemple/f1.pdf\t3"
    second = Rapport()
    preparer(prevus[:1], dossier, lambda p, f: adresses[f], second, ouvrir=stockage)
    assert second.fichiers["deja_la"] == 1 and len(stockage.vues) == 3


def test_un_nom_ne_sort_pas_du_dossier(tmp_path):
    with pytest.raises(ValueError):
        preparer([_prevu(1, 1, nom="../../ailleurs.pdf")], tmp_path / "f", lambda p, f: "https://s.test/1", Rapport(),
                 ouvrir=_Stockage({}))
