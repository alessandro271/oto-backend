"""Le découpage d'une page trop longue, sans rien perdre du texte (`decoupage.py`)."""
from __future__ import annotations

import re

import pytest

from scripts.vers_oto_core import decoupage
from scripts.vers_oto_core.decoupage import Morceau, blocs_estimes, decouper


@pytest.fixture
def petites_bornes(monkeypatch):
    monkeypatch.setattr(decoupage, "CARACTERES_CIBLE", 120)
    monkeypatch.setattr(decoupage, "BLOCS_CIBLE", 4)


def _tout(m: Morceau) -> str:
    return "\n".join([m.corps, *(_tout(e) for e in m.enfants)])


def _mots(texte: str) -> list[str]:
    return re.findall(r"\w+", texte)


def test_une_page_qui_tient_reste_entiere():
    assert decouper("T", "Un paragraphe.") == Morceau("T", "Un paragraphe.")


def test_blocs_estimes_par_exces():
    texte = "# Titre\n\nUn\nparagraphe.\n\n- un\n- deux\n\n```\nlignes\n\nde code\n```\n\n| a |\n| b |"
    assert blocs_estimes(texte) == 7


def test_decoupe_par_titres_puis_paragraphes(petites_bornes):
    texte = "Intro.\n\n# A\n\n" + "\n\n".join(f"Paragraphe {i} " + "x" * 40 for i in range(6)) + "\n\n# B\n\nCourt."
    m = decouper("Page", texte)
    assert (m.corps, [e.titre for e in m.enfants]) == ("Intro.", ["A", "B"])
    assert [e.titre for e in m.enfants[0].enfants] == ["A (1/3)", "A (2/3)", "A (3/3)"]
    assert m.enfants[1] == Morceau("B", "Court.")
    assert _mots(_tout(m)) == [w for w in _mots(texte) if w not in ("A", "B")]


def test_un_bloc_de_code_coupe_est_referme_et_rouvert(petites_bornes):
    code = "```python\n" + "\n".join(f"ligne_{i} = {i}" for i in range(20)) + "\n```"
    m = decouper("Code", code)
    assert len(m.enfants) > 1
    for enfant in m.enfants:
        assert enfant.corps.startswith("```python\n") and enfant.corps.endswith("\n```")
    assert [l for e in m.enfants for l in e.corps.split("\n")[1:-1]] == code.split("\n")[1:-1]


def test_une_ligne_trop_longue_coupee_entre_ses_mots(petites_bornes):
    ligne = " ".join(f"mot{i}" for i in range(80))
    m = decouper("Ligne", ligne)
    assert all(len(e.corps) <= 120 for e in m.enfants)
    assert " ".join(e.corps.strip() for e in m.enfants).split() == ligne.split()


def test_titres_dans_le_code_ignores(petites_bornes):
    texte = "```\n# pas un titre\n```\n\n" + "y " * 100
    m = decouper("P", texte)
    assert all("pas un titre" not in e.titre for e in m.enfants)
