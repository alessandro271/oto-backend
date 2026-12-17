"""La répartition des projets entre espaces et les hôtes des objets partagés (`repartition.py`)."""
from __future__ import annotations

import json

import pytest

from scripts.vers_oto_core.modele import Liens
from scripts.vers_oto_core.repartition import Hote, RepartitionInvalide, charger, hotes, une_seule


def _fichier(tmp_path, contenu):
    chemin = tmp_path / "repartition.json"
    chemin.write_text(json.dumps(contenu), encoding="utf-8")
    return chemin


_REPARTITION = {
    "espaces": {"a": [12, 40], "b": [7, 9], "b-prive": [55]},
    "procedures_non_liees": "b",
    "tableaux_exclus": [470],
    "motifs_tableaux_exclus": ["archive-*"],
    "hors_org_admis": {"40": 168},
}


def test_charger_une_repartition(tmp_path):
    r = charger(_fichier(tmp_path, _REPARTITION))
    assert r.ordre() == [12, 40, 7, 9, 55]
    assert (r.espace_de(9), r.espace_de(55)) == ("b", "b-prive")
    assert r.tableau_exclu(470, "x") and r.tableau_exclu(3, "archive-2024") and not r.tableau_exclu(3, "registre")
    assert (r.org_de_lecture(40, 2), r.org_de_lecture(12, 2)) == (168, 2)


@pytest.mark.parametrize("contenu", [
    {"espaces": {"a": [1], "b": [1]}},
    {"espaces": {"a": [1]}, "procedures_non_liees": "z"},
    {"espaces": {"a": [1]}, "hors_org_admis": {"2": 5}},
    {"espaces": {"a": ["1"]}},
    {"espaces": {}},
    {"espaces": {"a": [1]}, "inconnue": True},
    {"espaces": {"a": [1]}, "procedures_par_id": {"z": [3]}},
])
def test_repartition_ambigue_refusee(tmp_path, contenu):
    with pytest.raises(RepartitionInvalide):
        charger(_fichier(tmp_path, contenu))


def test_hote_premier_projet_qui_lie_dans_l_ordre_du_fichier(tmp_path):
    r = charger(_fichier(tmp_path, _REPARTITION))
    liens = {
        12: Liens(12, 2, [(3, "registre")], []),
        40: Liens(40, 168, [(5, "suivi")], ["p1"]),
        7: Liens(7, 2, [(3, "registre"), (470, "journal"), (8, "archive-x")], ["p1", "p2"]),
        9: Liens(9, 2, [(5, "suivi")], []),
        55: Liens(55, 2, [], ["p2"]),
    }
    assert hotes(r, liens) == {
        ("tableau", "3"): Hote(12, "a"), ("tableau", "5"): Hote(40, "a"),
        ("procedure", "p1"): Hote(40, "a"), ("procedure", "p2"): Hote(7, "b"),
    }


def test_hotes_exigent_les_liens_de_chaque_projet(tmp_path):
    with pytest.raises(RepartitionInvalide):
        hotes(charger(_fichier(tmp_path, _REPARTITION)), {12: Liens(12, 2, [], [])})


def test_sans_retire_un_projet_partout():
    r = une_seule([1, 2, 3]).sans({2})
    assert r.ordre() == [1, 3]
