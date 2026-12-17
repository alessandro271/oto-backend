"""Un projet synthétique rendu en arbre oto-core (`scripts/vers_oto_core/correspondance.py`)."""
from __future__ import annotations

from collections import Counter

from scripts.vers_oto_core.correspondance import (CELLULE_MAX, COLONNE_ID, PAGE_MAX, Parametres, convertir,
                                                  page_md, tableau_csv, valeur_cellule)
from scripts.vers_oto_core.modele import Fichier, Page, Procedure, Projet, Tableau
from scripts.vers_oto_core.rapport import Rapport
from scripts.vers_oto_core.repartition import Hote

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


def _entrees(*projets, parametres=None):
    rapport = Rapport()
    arbre = convertir(list(projets), rapport, parametres)
    return {e.nom: e.texte for e in arbre.entrees}, rapport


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


def test_cellule_trop_longue_va_dans_une_page_liee():
    long = [{"_id": "a", "code": "A", "montant": 1, "etat": "mot " * (CELLULE_MAX // 4 + 10)}]
    projet = _projet(tableaux=[_tableau(lignes=long), _tableau(ns=8, lignes=[])])
    entrees, rapport = _entrees(projet)
    assert rapport.bloquants == []
    csv = entrees["projet_exemple/tableaux/Registre 7.csv"].split("\r\n")
    assert csv[1] == "A;[[projet_exemple/tableaux/registre_7_cellules/etat_a|texte complet (10040 caractères)]];1"
    assert "etat — A" in entrees["projet_exemple/tableaux/registre_7_cellules/etat_a.md"]
    assert ("mot " * (CELLULE_MAX // 4 + 10)).strip() in entrees["projet_exemple/tableaux/registre_7_cellules/etat_a.md"]
    assert "projet_exemple/tableaux/registre_7_cellules.md" in entrees
    assert rapport.comptes["cellule_en_page"] == 1
    assert {"motif": "tableau_vide", "projet": 1, "tableau": 8} in rapport.laisses


def test_sans_deposeur_une_cellule_trop_longue_refuse_le_tableau():
    long = [{"_id": "a", "code": "A", "etat": "x" * (CELLULE_MAX + 1)}]
    assert tableau_csv(_tableau(lignes=long), Counter()) == (None, "cellule_trop_longue")


def test_page_trop_longue_decoupee_par_titres_jamais_vide():
    sections = [f"## Partie {i}\n\n" + ("phrase assez longue. " * 4_000) for i in range(4)]
    corps = "Introduction.\n\n" + "\n\n".join(sections)
    assert len(corps) > PAGE_MAX
    entrees, rapport = _entrees(_projet(pages=[Page(1, None, "Énorme", "doc", None, 1, corps)],
                                        tableaux=[], procedures=[], fichiers=[]))
    parent = entrees["projet_exemple/enorme.md"]
    assert "Introduction." in parent and "[[projet_exemple/enorme/partie_0|Partie 0]]" in parent
    assert [n for n in entrees if n.startswith("projet_exemple/enorme/")] == [
        f"projet_exemple/enorme/partie_{i}.md" for i in range(4)]
    assert all(len(t) <= PAGE_MAX for t in entrees.values())
    assert sum(t.count("phrase assez longue.") for t in entrees.values()) == 16_000
    assert (rapport.comptes["page_decoupee"], rapport.comptes["sous_page_de_decoupe"]) == (1, 4)


def test_freres_au_meme_titre_et_parent_absent():
    pages = [Page(1, None, "Notes", "doc", None, 1, "a"), Page(2, None, "notes", "doc", None, 2, "b"),
             Page(3, 404, "Orpheline", "doc", None, 3, "c")]
    entrees, rapport = _entrees(_projet(pages=pages, tableaux=[], procedures=[], fichiers=[]))
    assert {"projet_exemple/notes.md", "projet_exemple/notes_2.md", "projet_exemple/orpheline.md"} <= set(entrees)
    assert rapport.comptes["page_parent_absent"] == 1


def test_inventaire_des_fichiers_avec_leur_emplacement_prevu():
    fichiers = [Fichier(5, "piece.pdf", "application/pdf", 1000, None, None),
                Fichier(6, "Piece.pdf", "application/pdf", 20, None, None)]
    racine = "admin/archives/oto-cx/fichiers"
    rapport = Rapport()
    arbre = convertir([_projet(fichiers=fichiers)], rapport, Parametres(racine_fichiers=racine))
    inventaire = next(e.texte for e in arbre.entrees if e.nom == "projet_exemple/fichiers_du_projet.md")
    assert f"`{racine}/1-projet-exemple/piece.pdf` (1000 octets" in inventaire
    assert f"`{racine}/1-projet-exemple/Piece (2).pdf` (20 octets" in inventaire
    assert [p.chemin for p in arbre.fichiers] == ["1-projet-exemple/piece.pdf", "1-projet-exemple/Piece (2).pdf"]


def test_partages_sortants_listes_perdus_a_l_import():
    projet = _projet()
    projet.partages.append({"objet": "projet", "objet_id": 1, "vers": "org", "cible": 99})
    _, rapport = _entrees(projet)
    assert rapport.partages_perdus == [
        {"projet": 1, "objet": "projet", "objet_id": 1, "vers": "org", "cible": 99, "issue": "perdu à l'import"}]


def test_procedures_de_l_org_non_liees_a_la_racine():
    orga = [Procedure("50", "veille-hebdo", "Veille hebdo", None, 1, "Voir [[Méthode]].", False)]
    entrees, rapport = _entrees(_projet(), parametres=Parametres(procedures_org=orga))
    assert "procedures.md" in entrees
    assert "kind: procedure" in entrees["procedures/veille_hebdo.md"]
    assert "[[projet_exemple/methode|Méthode]]" in entrees["procedures/veille_hebdo.md"]
    assert rapport.comptes["procedure_org_non_liee"] == 1


def test_hote_dans_un_autre_espace_mention_et_rapport():
    hotes = {("tableau", "7"): Hote(40, "autre"), ("procedure", "9"): Hote(1, "ici")}
    entrees, rapport = _entrees(_projet(), parametres=Parametres(espace="ici", hotes=hotes))
    assert not any(n.endswith(".csv") for n in entrees)
    assert "Registre 7 : posé dans l'espace « autre »" in entrees["projet_exemple/tableaux.md"]
    assert {"motif": "partage_entre_espaces", "projet": 1, "genre": "tableau", "cible": "7",
            "hote": 40, "espace_hote": "autre"} in rapport.laisses
    assert "projet_exemple/procedures/suivi_mensuel.md" in entrees


def test_tableau_exclu_ni_pose_ni_hote():
    exclu = Parametres(tableau_exclu=lambda ns, nom: nom.startswith("registre"))
    entrees, rapport = _entrees(_projet(), parametres=exclu)
    assert not any(n.endswith(".csv") for n in entrees) and "projet_exemple/tableaux.md" not in entrees
    assert {"motif": "tableau_exclu", "projet": 1, "tableau": 7} in rapport.laisses


def test_deux_projets_un_tableau_partage_pose_une_fois():
    a = _projet(1, "Alpha", tableaux=[_tableau(partage=True)])
    b = _projet(2, "Beta", pages=[Page(10, None, "Vue", "doc", None, 1, "```oto-data\n7\n```\n[[Méthode]]")],
                tableaux=[_tableau(partage=True)], procedures=[], fichiers=[])
    entrees, rapport = _entrees(a, b)
    assert [n for n in entrees if n.endswith(".csv")] == ["alpha/tableaux/Registre 7.csv"]
    assert "```reference\nalpha/tableaux/registre_7\n```" in entrees["beta/vue.md"]
    assert "[[alpha/methode|Méthode]]" in entrees["beta/vue.md"]
    assert "[[alpha/tableaux/registre_7|Registre 7]]" in entrees["beta/tableaux.md"]
    assert rapport.comptes["tableau_lie_par_lien"] == 1
