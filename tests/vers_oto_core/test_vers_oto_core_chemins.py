"""Les segments d'arrivée calculés comme oto-core les tire d'un nom (`scripts/vers_oto_core/chemins.py`)."""
from __future__ import annotations

from scripts.vers_oto_core.chemins import SANS_TITRE, Freres, nom_de_fichier, segment_de, slug_de


def test_slug_comme_oto_core():
    assert slug_de("Comptabilité & fiscal") == "comptabilite_fiscal"
    assert slug_de("Œuvre — cœur") == "oeuvre_coeur"
    assert slug_de("__Déjà là__") == "deja_la"
    assert slug_de("2026-11 relevé") == "2026_11_releve"


def test_slug_coupe_au_dernier_mot_entier():
    titre = "Un titre de page assez long pour dépasser soixante caractères sans peine"
    assert slug_de(titre) == "un_titre_de_page_assez_long_pour_depasser_soixante"
    assert slug_de("x" * 70) == "x" * 60


def test_segment_sans_lettre_ni_chiffre():
    assert segment_de("— ! —") == SANS_TITRE


def test_slug_idempotent_sur_un_segment():
    for texte in ("Relevé de facturation 2026-10", "Paie & RH", "x" * 80):
        assert slug_de(slug_de(texte)) == slug_de(texte)


def test_freres_rendent_des_segments_uniques():
    freres = Freres()
    assert [freres.prendre("notes") for _ in range(3)] == ["notes", "notes_2", "notes_3"]


def test_prendre_titre_garde_un_nom_lisible_et_un_segment_libre():
    freres = Freres()
    assert freres.prendre_titre("Suivi mensuel") == ("Suivi mensuel", "suivi_mensuel")
    nom, segment = freres.prendre_titre("Suivi  mensuel")
    assert segment == "suivi_mensuel_2" and segment_de(nom) == segment


def test_prendre_titre_long_ne_boucle_pas():
    freres = Freres()
    titre = "Un très long libellé de tableau qui dépasse à lui seul la borne des segments"
    segments = {freres.prendre_titre(titre)[1] for _ in range(4)}
    assert len(segments) == 4 and all(len(s) <= 60 for s in segments)


def test_nom_de_fichier_sur():
    assert nom_de_fichier("Achats / ventes\\2026") == "Achats - ventes - 2026"
    assert nom_de_fichier(".caché") == "caché"
    assert nom_de_fichier("") == SANS_TITRE
