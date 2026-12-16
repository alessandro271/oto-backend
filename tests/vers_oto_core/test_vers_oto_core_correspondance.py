"""Un projet synthétique rendu en arbre oto-core (`scripts/vers_oto_core/correspondance.py`)."""
from __future__ import annotations

from collections import Counter

from scripts.vers_oto_core.correspondance import (CELLULE_MAX, COLONNE_ID, PAGE_MAX, convertir, page_md,
                                                  tableau_csv, valeur_cellule)
from scripts.vers_oto_core.modele import Fichier, Page, Procedure, Projet, Tableau
from scripts.vers_oto_core.rapport import Rapport

HOTE = "tableau.exemple.test"


def _tableau(ns=7, cle="code", lignes=None, partage=False, champs=None) -> Tableau:
    return Tableau(
        ns_id=ns, nom=f"registre-{ns}", libelle=f"Registre {ns}", slot="sortie", cle=cle,
        champs=champs if champs is not None else [
            {"key": "code", "type": "text", "required": True},
            {"key": "etat", "type": "enum", "options": ["ouvert", "clos"]},
            {"key": "montant", "type": "number"},
        ],
        lignes=lignes if lignes is not None else [
            {"_id": "a1", "code": "A", "etat": {"valeur": "ouvert", "comment": "vu le 01/01"}, "montant": 12.5},
            {"_id": "a2", "code": "B", "etat": "@empty", "montant": 3},
        ],
        partage=partage,
    )


def _projet(pid=1, nom="Projet Exemple", pages=None, tableaux=None, procedures=None, fichiers=None) -> Projet:
    return Projet(
        id=pid, nom=nom, brief="Le brief, voir [[Méthode]].", hote=HOTE,
        pages=pages if pages is not None else [
            Page(1, None, "Méthode", "doc", "Comment on fait.", 16, "# Méthode\n\nVoir [[Annexe]] et <tool:x>."),
            Page(2, 1, "Annexe", "note", None, 16, f"Retour à [la méthode](https://{HOTE}/projects/{pid}?doc=1)."),
            Page(3, None, "Compte rendu", "source", None, 32, "```oto-data\n7\n```"),
        ],
        tableaux=tableaux if tableaux is not None else [_tableau()],
        procedures=procedures if procedures is not None else [
            Procedure("9", "suivi-mensuel", "Suivi mensuel", "Chaque mois.", 4, "Écrire dans <slot:sortie>.", False)],
        fichiers=fichiers if fichiers is not None else [Fichier(5, "piece.pdf", "application/pdf", 1000, "Pièce", None)],
        liens_morts=["tableau:99"], liens_sans_equivalent=["connecteur:exemple"],
        slots={"sortie": ("tableau", 7)},
    )


def _entrees(*projets):
    rapport = Rapport()
    return {e.nom: e.texte for e in convertir(list(projets), rapport)}, rapport


def test_arbre_d_un_projet():
    entrees, rapport = _entrees(_projet())
    assert sorted(entrees) == [
        "projet_exemple.md",
        "projet_exemple/compte_rendu.md",
        "projet_exemple/fichiers_du_projet.md",
        "projet_exemple/methode.md",
        "projet_exemple/methode/annexe.md",
        "projet_exemple/procedures.md",
        "projet_exemple/procedures/suivi_mensuel.md",
        "projet_exemple/tableaux.md",
        "projet_exemple/tableaux/Registre 7.csv",
    ]
    assert rapport.comptes["noeud"] == 9 and rapport.bloquants == []
    assert {"motif": "lien_mort", "projet": 1, "cible": "tableau:99"} in rapport.laisses


def test_corps_reecrits_vers_les_chemins():
    entrees, _ = _entrees(_projet())
    assert "[[projet_exemple/methode/annexe|Annexe]]" in entrees["projet_exemple/methode.md"]
    assert "`x`" in entrees["projet_exemple/methode.md"]
    assert "[[projet_exemple/methode|la méthode]]" in entrees["projet_exemple/methode/annexe.md"]
    assert "```reference\nprojet_exemple/tableaux/registre_7\n```" in entrees["projet_exemple/compte_rendu.md"]
    assert "[[projet_exemple/tableaux/registre_7|sortie]]" in entrees["projet_exemple/procedures/suivi_mensuel.md"]
    assert "[[projet_exemple/methode|Méthode]]" in entrees["projet_exemple.md"]


def test_frontmatter_titre_resume_et_genre():
    entrees, _ = _entrees(_projet())
    assert entrees["projet_exemple/methode.md"].startswith(
        '---\ntitle: "Méthode"\nsummary: "Comment on fait."\n---\n')
    assert "kind: procedure" in entrees["projet_exemple/procedures/suivi_mensuel.md"]
    assert page_md('Le "bon" choix', None, "").startswith("---\ntitle: 'Le \"bon\" choix'\n---")
    assert page_md("L'\"autre\"", None, "").startswith('---\ntitle: "Lautre"\n---')


def test_csv_cle_en_tete_couches_et_vides():
    entrees, rapport = _entrees(_projet())
    csv = entrees["projet_exemple/tableaux/Registre 7.csv"].split("\r\n")
    assert csv[:3] == ["code;etat;montant", "A;ouvert;12.5", "B;;3"]
    c = rapport.comptes
    assert (c["couche_comment_perdue"], c["vide_justifie_perdu"], c["colonne_enum_en_texte"]) == (1, 1, 1)


def test_sans_cle_declaree_la_colonne_id_est_ajoutee():
    c = Counter()
    texte, motif = tableau_csv(_tableau(cle=None), c)
    assert motif is None and texte.split("\r\n")[0] == f"{COLONNE_ID};code;etat;montant"
    assert c["cle_id_oto_ajoutee"] == 1


def test_cle_en_double_retombe_sur_l_identifiant():
    lignes = [{"_id": "x", "code": "A"}, {"_id": "y", "code": "A"}]
    texte, _ = tableau_csv(_tableau(lignes=lignes), Counter())
    assert texte.startswith(f"{COLONNE_ID};")


def test_valeurs_relues_au_meme_type():
    c = Counter()
    assert [valeur_cellule(v, c) for v in (True, 3.0, 1e-7, None, {"a": 1}, "'=1", "a;b")] == [
        "true", "3", "0.0000001", "", '{"a": 1}', "''=1", "a;b"]
    texte, _ = tableau_csv(_tableau(cle=None, lignes=[{"_id": "z", "code": 'dit "oui"; non'}]), c)
    assert '"dit ""oui""; non"' in texte


def test_ce_que_l_import_refuserait_est_bloquant():
    long = [{"_id": "a", "code": "A", "montant": 1, "etat": "x" * (CELLULE_MAX + 1)}]
    projet = _projet(pages=[Page(1, None, "Énorme", "doc", None, 1, "x" * (PAGE_MAX + 1))],
                     tableaux=[_tableau(lignes=long), _tableau(ns=8, lignes=[])])
    entrees, rapport = _entrees(projet)
    assert {b["motif"] for b in rapport.bloquants} == {"page_trop_longue", "cellule_trop_longue"}
    assert {"motif": "tableau_vide", "projet": 1, "tableau": 8} in rapport.laisses
    assert entrees["projet_exemple/enorme.md"].endswith("---\n\n\n")
    assert not any(nom.endswith(".csv") for nom in entrees)


def test_freres_au_meme_titre_et_parent_absent():
    pages = [Page(1, None, "Notes", "doc", None, 1, "a"), Page(2, None, "notes", "doc", None, 2, "b"),
             Page(3, 404, "Orpheline", "doc", None, 3, "c")]
    entrees, rapport = _entrees(_projet(pages=pages, tableaux=[], procedures=[], fichiers=[]))
    assert {"projet_exemple/notes.md", "projet_exemple/notes_2.md", "projet_exemple/orpheline.md"} <= set(entrees)
    assert rapport.comptes["page_parent_absent"] == 1


def test_deux_projets_un_tableau_partage_pose_une_fois():
    a = _projet(1, "Alpha", tableaux=[_tableau(partage=True)])
    b = _projet(2, "Beta", pages=[Page(10, None, "Vue", "doc", None, 1, "```oto-data\n7\n```\n[[Méthode]]")],
                tableaux=[_tableau(partage=True)], procedures=[], fichiers=[])
    entrees, rapport = _entrees(a, b)
    assert [n for n in entrees if n.endswith(".csv")] == ["alpha/tableaux/Registre 7.csv"]
    assert "```reference\nalpha/tableaux/registre_7\n```" in entrees["beta/vue.md"]
    assert "[[alpha/methode|Méthode]]" in entrees["beta/vue.md"]
    assert rapport.comptes["tableau_deja_pose"] == 1
