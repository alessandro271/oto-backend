"""Les liens d'oto 1 réécrits vers les chemins d'oto-core (`scripts/vers_oto_core/liens.py`)."""
from __future__ import annotations

from collections import Counter

from scripts.vers_oto_core.liens import Cibles, reecrire

HOTE = "tableau.exemple.test"


def _cibles() -> Cibles:
    return Cibles(
        titres_locaux={"guide interne": ["p/guide_interne"], "doublon": ["p/a", "p/b"]},
        titres_globaux={"page voisine": ["q/page_voisine"], "guide interne": ["q/autre"]},
        docs={12: "p/guide_interne"},
        tableaux={7: "p/tableaux/registre"},
        noms_tableaux={"registre": "p/tableaux/registre"},
        slots={"sortie": "p/tableaux/registre"},
        hote=HOTE,
    )


def test_lien_par_titre_local_d_abord():
    c = Counter()
    assert reecrire("Voir [[Guide interne]].", _cibles(), c) == "Voir [[p/guide_interne|Guide interne]]."
    assert c["lien_titre_relie"] == 1


def test_lien_par_titre_d_un_autre_projet_et_sans_cible():
    c = Counter()
    texte = reecrire("[[Page voisine]] et [[Inconnue]] et [[Doublon]]", _cibles(), c)
    assert texte == "[[q/page_voisine|Page voisine]] et Inconnue et Doublon"
    assert (c["lien_titre_relie"], c["lien_titre_sans_cible"], c["lien_titre_ambigu"]) == (1, 1, 1)


def test_adresses_d_une_page_et_d_un_tableau():
    c = Counter()
    texte = reecrire(
        f"[la fiche](https://{HOTE}/projects/3?doc=12) ; https://{HOTE}/data/7 ; "
        f"[ailleurs](https://{HOTE}/projects/3?doc=99) ; [externe](https://autre.test/?doc=12) ; [court](doc:12)",
        _cibles(), c)
    assert texte == (
        "[[p/guide_interne|la fiche]] ; [[p/tableaux/registre]] ; "
        f"[ailleurs](https://{HOTE}/projects/3?doc=99) ; [externe](https://autre.test/?doc=12) ; "
        "[[p/guide_interne|court]]")
    assert (c["lien_doc_relie"], c["lien_tableau_relie"], c["lien_doc_hors_import"]) == (2, 1, 1)


def test_rien_n_est_reecrit_dans_le_code():
    c = Counter()
    texte = "```\n[[Guide interne]]\n```\nen ligne `[[Guide interne]]` puis [[Guide interne]]"
    assert reecrire(texte, _cibles(), c).splitlines() == [
        "```", "[[Guide interne]]", "```",
        "en ligne `[[Guide interne]]` puis [[p/guide_interne|Guide interne]]"]
    assert c["lien_titre_relie"] == 1


def test_bloc_oto_data_devient_reference():
    c = Counter()
    texte = reecrire("avant\n```oto-data\n7\n```\n```oto-data\ninconnu\n```", _cibles(), c)
    assert texte == "avant\n```reference\np/tableaux/registre\n```\n```oto-data\ninconnu\n```"
    assert (c["oto_data_relie"], c["oto_data_sans_cible"]) == (1, 1)


def test_balises_d_une_procedure():
    c = Counter()
    texte = reecrire("Appeler <tool:data_write> sur <slot:sortie> puis <slot:absent>.", _cibles(), c)
    assert texte == "Appeler `data_write` sur [[p/tableaux/registre|sortie]] puis `absent`."
    assert (c["balise_outil"], c["balise_slot_reliee"], c["balise_slot_sans_cible"]) == (1, 1, 1)


def test_image_d_oto_comptee_et_gardee():
    c = Counter()
    texte = f"![schéma](https://{HOTE}/files/1.png)"
    assert reecrire(texte, _cibles(), c) == texte
    assert c["image_oto_non_transferee"] == 1


def test_bloc_jamais_ferme_reste_tel_quel():
    c = Counter()
    texte = "```\n[[Guide interne]]"
    assert reecrire(texte, _cibles(), c) == texte
