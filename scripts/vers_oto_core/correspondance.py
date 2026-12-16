"""La correspondance : les projets d'un espace d'arrivée rendus en entrées d'un arbre oto-core.

| oto 1                          | oto-core (ZIP de `node.import_tree`)                       |
|--------------------------------|------------------------------------------------------------|
| projet (nom, brief)            | page racine `<projet>.md` + dossier `<projet>/`            |
| page (doc, note, source)       | page `.md` ; une page à enfants : `<page>.md` + `<page>/`  |
| sous-page (`parent_id`)        | le même arbre, par dossiers                                |
| description (chapô)            | `summary` du frontmatter                                   |
| tableau lié (schéma, lignes)   | `tableaux/<libellé>.csv`, types et clé redéduits à l'import|
| cellule trop longue            | une page sous `tableaux/<tableau>_cellules/`, la cellule y renvoie |
| procédure liée                 | `procedures/<slug>.md`, `kind: procedure`                  |
| procédure de l'org non liée    | `procedures/<slug>.md` à la racine de l'espace qui les reçoit |
| page trop longue               | découpée par titres en sous-pages (`decoupage`)            |
| fichiers bruts                 | page d'inventaire : l'emplacement prévu de chaque fichier  |
| liens `[[Titre]]`, adresses    | `[[chemin|libellé]]` ; bloc `oto-data` → `reference`       |

Deux passes : la première pose chaque chemin (tous projets), la seconde écrit les corps,
leurs liens réécrits vers ces chemins.

Un tableau ou une procédure que plusieurs projets lient n'est posé qu'une fois, chez son
HÔTE (`Parametres.hotes`, le premier projet qui le lie dans la répartition ; à défaut, le
premier de cette conversion). Les autres projets en reçoivent un lien dans leur page
« Tableaux » ou « Procédures » ; quand l'hôte est dans un autre espace, le lien n'est
qu'une mention, et le rapport le dit (`partage_entre_espaces`).

Rien n'est coupé ni importé vide. Ce que l'import refuserait encore est dit au rapport
(`bloquants`) et n'entre pas dans l'arbre : un tableau de plus de `LIGNES_MAX` lignes ou
`COLONNES_MAX` colonnes. Un tableau vide est laissé : l'import ne déduit aucune clé sans
ligne.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Optional

from .chemins import Freres, nom_de_fichier, segment_de, slug_de
from .decoupage import Morceau, decouper
from .liens import Cibles, reecrire, titre_normalise
from .modele import Fichier, Page, Procedure, Projet, Tableau
from .rapport import Rapport
from .repartition import Hote

# Les bornes d'oto-core (`schemas/nodes.ts`, `schemas/table-write.ts`).
PAGE_MAX = 300_000
TITRE_MAX = 200
LIGNES_MAX = 5_000
COLONNES_MAX = 100
CELLULE_MAX = 10_000

# La colonne qui porte l'identifiant d'oto 1 d'une ligne, quand le tableau n'a pas de clé.
COLONNE_ID = "id_oto_cx"
_SYSTEME = {"_id", "_created_at", "_updated_at", "_revision"}
_CONTRAINTES = ("options", "required", "required_when", "pattern", "max_length", "lifecycle",
                "readonly", "agent_access", "claimable", "unique", "required_layers")
# Une liste d'oto-core porte au plus 500 éléments : celles écrites ici en portent 400.
_PAR_LISTE = 400


@dataclass
class Entree:
    """Un fichier de l'arbre : son nom dans le ZIP et son texte."""
    nom: str
    texte: str


@dataclass(frozen=True)
class FichierPrevu:
    """Un fichier brut et son emplacement prévu, relatif à la racine des fichiers :
    `<id>-<slug-du-projet>/<nom>`."""
    projet_id: int
    fichier: Fichier
    chemin: str


@dataclass
class Arbre:
    entrees: list[Entree]
    fichiers: list[FichierPrevu]


def _aucun_exclu(ns: int, nom: str) -> bool:
    return False


@dataclass
class Parametres:
    """Ce que la conversion d'un espace reçoit de sa répartition (tout vide : un seul espace)."""
    espace: str = ""
    hotes: Optional[dict[tuple[str, str], Hote]] = None
    tableau_exclu: Callable[[int, str], bool] = _aucun_exclu
    # Les procédures de l'org qu'aucun projet de la répartition ne lie, si cet espace les reçoit.
    procedures_org: list[Procedure] = field(default_factory=list)
    # La racine où les fichiers bruts seront déposés (affichée dans les inventaires).
    racine_fichiers: Optional[str] = None


@dataclass
class _Place:
    """Où va un nœud : son dossier dans le ZIP, son segment, et son chemin d'arrivée."""
    dossier: str
    segment: str
    nom_fichier: str = ""

    @property
    def chemin(self) -> str:
        return f"{self.dossier}/{self.segment}" if self.dossier else self.segment

    @property
    def md(self) -> str:
        return f"{self.chemin}.md"


@dataclass
class _Plan:
    racines: dict[int, _Place] = field(default_factory=dict)
    pages: dict[tuple[int, int], _Place] = field(default_factory=dict)
    enfants: dict[tuple[int, Optional[int]], list[Page]] = field(default_factory=dict)
    # Les segments déjà pris sous chaque nœud (des sous-pages de découpe peuvent s'y ajouter).
    freres: dict[str, Freres] = field(default_factory=dict)
    tableaux: dict[int, _Place] = field(default_factory=dict)
    procedures: dict[str, _Place] = field(default_factory=dict)
    speciaux: dict[tuple[int, str], _Place] = field(default_factory=dict)
    procedures_org: Optional[_Place] = None
    hotes: dict[tuple[str, str], Hote] = field(default_factory=dict)


# ── Frontmatter et cellules ───────────────────────────────────────────────────

def _une_ligne(texte: str, maximum: int) -> str:
    return " ".join(texte.split())[:maximum]


def _guillemets(valeur: str) -> str:
    """Le lecteur de frontmatter d'oto-core prend ce qu'entourent les guillemets, sans
    échappement : celui que la valeur ne porte pas (la règle de son export, `formats.ts`)."""
    if '"' not in valeur:
        return f'"{valeur}"'
    if "'" not in valeur:
        return f"'{valeur}'"
    return '"' + valeur.replace('"', "").replace("'", "") + '"'


def page_md(titre: str, resume: Optional[str], corps: str, procedure: bool = False) -> str:
    tete = ["---", f"title: {_guillemets(_une_ligne(titre, TITRE_MAX))}"]
    if resume and resume.strip():
        tete.append(f"summary: {_guillemets(_une_ligne(resume, TITRE_MAX))}")
    if procedure:
        tete.append("kind: procedure")
    tete.append("---")
    return "\n".join(tete) + "\n\n" + corps.strip("\n") + "\n"


def valeur_cellule(brute: Any, comptes: Counter) -> str:
    """Une cellule d'oto 1 (couches imbriquées) en texte de CSV que l'import relit au même type."""
    if isinstance(brute, dict) and "valeur" in brute:
        for couche in ("comment", "link", "origine"):
            if brute.get(couche) not in (None, ""):
                comptes[f"couche_{couche}_perdue"] += 1
        brute = brute["valeur"]
    if brute == "@empty":
        comptes["vide_justifie_perdu"] += 1
        return ""
    if brute is None:
        return ""
    if isinstance(brute, bool):
        return "true" if brute else "false"
    if isinstance(brute, int):
        return str(brute)
    if isinstance(brute, float):
        if not math.isfinite(brute):
            return str(brute)
        if brute.is_integer():
            return str(int(brute))
        return format(Decimal(repr(brute)), "f")
    if isinstance(brute, (dict, list)):
        comptes["cellule_json_en_texte"] += 1
        return json.dumps(brute, ensure_ascii=False)
    texte = str(brute)
    # L'import retire l'apostrophe qu'un export pose devant une formule : on la double.
    return "'" + texte if len(texte) > 1 and texte[0] == "'" and texte[1] in "=+-@\t\r" else texte


def _csv(colonnes: list[str], lignes: list[list[str]]) -> str:
    def cellule(texte: str) -> str:
        return '"' + texte.replace('"', '""') + '"' if any(c in texte for c in ';"\r\n') else texte
    return "\r\n".join(";".join(cellule(v) for v in ligne) for ligne in [colonnes, *lignes]) + "\r\n"


def tableau_csv(tableau: Tableau, comptes: Counter, hote: Optional[str] = None,
                deposer: Optional[Callable[[str, str, str], str]] = None) -> tuple[Optional[str], Optional[str]]:
    """Le CSV d'un tableau, colonne clé en tête, ou `(None, motif)` si l'import le refuserait.

    Une cellule de plus de `CELLULE_MAX` caractères n'est jamais coupée : `deposer(colonne,
    ligne, texte)` en fait une page et rend la valeur qui la remplace (un lien vers elle) ;
    sans `deposer`, le tableau est refusé. Une cellule qui porte une adresse d'oto 1 reste
    telle quelle (l'import ne recolle une cellule que si elle vaut un chemin) : elle est
    comptée, à recoller après l'import."""
    declares = [c["key"] for c in tableau.champs if c.get("key")]
    vus = list(declares)
    for ligne in tableau.lignes:
        for cle in ligne:
            if cle not in _SYSTEME and "." not in cle and cle not in vus:
                vus.append(cle)
    comptes["contrainte_colonne_perdue"] += sum(
        1 for c in tableau.champs if any(c.get(k) not in (None, False, [], {}) for k in _CONTRAINTES))
    comptes["colonne_enum_en_texte"] += sum(1 for c in tableau.champs if c.get("type") == "enum")
    valeurs = [[valeur_cellule(ligne.get(col), comptes) for col in vus] for ligne in tableau.lignes]
    if hote:
        comptes["cellule_adresse_oto"] += sum(1 for v in valeurs for x in v if hote in x)
    cles = [v[vus.index(tableau.cle)].strip() for v in valeurs] if tableau.cle in vus else []
    if cles and all(cles) and len(set(cles)) == len(cles) and all(len(k) <= CELLULE_MAX for k in cles):
        rang = vus.index(tableau.cle)
        colonnes = [vus[rang], *vus[:rang], *vus[rang + 1:]]
        lignes = [[v[rang], *v[:rang], *v[rang + 1:]] for v in valeurs]
    else:
        comptes["cle_id_oto_ajoutee"] += 1
        colonnes = [COLONNE_ID, *vus]
        lignes = [[str(ligne.get("_id") or ""), *v] for ligne, v in zip(tableau.lignes, valeurs)]
        if not all(ligne[0] for ligne in lignes):
            return None, "ligne_sans_identifiant"
    if len(lignes) > LIGNES_MAX:
        return None, "trop_de_lignes"
    if len(colonnes) > COLONNES_MAX:
        return None, "trop_de_colonnes"
    for ligne in lignes:
        for rang in range(1, len(ligne)):
            if len(ligne[rang]) > CELLULE_MAX:
                if deposer is None:
                    return None, "cellule_trop_longue"
                ligne[rang] = deposer(colonnes[rang], ligne[0], ligne[rang])
                comptes["cellule_en_page"] += 1
    comptes["ligne"] += len(lignes)
    comptes["colonne"] += len(colonnes)
    return _csv(colonnes, lignes), None


# ── Passe 1 : les chemins ─────────────────────────────────────────────────────

def _ordre(page: Page) -> tuple:
    return (page.position is None, page.position or 0, titre_normalise(page.titre), page.id)


def _hotes_locaux(projets: list[Projet], parametres: Parametres) -> dict[tuple[str, str], Hote]:
    """Sans répartition : l'hôte est le premier projet de la conversion qui lie l'objet."""
    hotes: dict[tuple[str, str], Hote] = {}
    for projet in projets:
        for t in projet.tableaux:
            if not parametres.tableau_exclu(t.ns_id, t.nom):
                hotes.setdefault(("tableau", str(t.ns_id)), Hote(projet.id, parametres.espace))
        for p in projet.procedures:
            hotes.setdefault(("procedure", p.ref), Hote(projet.id, parametres.espace))
    return hotes


def _planifier(projets: list[Projet], parametres: Parametres, rapport: Rapport) -> _Plan:
    plan = _Plan(hotes=parametres.hotes if parametres.hotes is not None else _hotes_locaux(projets, parametres))
    racines = Freres()
    plan.freres[""] = racines
    if parametres.procedures_org:
        plan.procedures_org = _Place("", racines.prendre("procedures"))
    for projet in projets:
        racine = _Place("", racines.prendre(segment_de(slug_de(projet.nom))))
        plan.racines[projet.id] = racine
        freres_racine = plan.freres[racine.chemin] = Freres()
        for special in ("tableaux", "procedures", "fichiers_du_projet"):
            place = _Place(racine.chemin, freres_racine.prendre(special))
            plan.speciaux[(projet.id, special)] = place
            plan.freres[place.chemin] = Freres()
        ids = {p.id for p in projet.pages}
        for page in projet.pages:
            parent = page.parent_id if page.parent_id in ids else None
            if page.parent_id is not None and parent is None:
                rapport.comptes["page_parent_absent"] += 1
            plan.enfants.setdefault((projet.id, parent), []).append(page)
        for groupe in plan.enfants.values():
            groupe.sort(key=_ordre)

        def poser(parent: Optional[int], dossier: str) -> None:
            for page in plan.enfants.get((projet.id, parent), []):
                place = _Place(dossier, plan.freres[dossier].prendre(segment_de(slug_de(page.titre))))
                plan.pages[(projet.id, page.id)] = place
                plan.freres[place.chemin] = Freres()
                poser(page.id, place.chemin)

        poser(None, racine.chemin)
        hote = Hote(projet.id, parametres.espace)
        dossier = plan.speciaux[(projet.id, "tableaux")].chemin
        for tableau in projet.tableaux:
            if plan.hotes.get(("tableau", str(tableau.ns_id))) == hote and tableau.ns_id not in plan.tableaux:
                nom, seg = plan.freres[dossier].prendre_titre(tableau.libelle or tableau.nom)
                plan.tableaux[tableau.ns_id] = _Place(dossier, seg, f"{nom}.csv")
        dossier = plan.speciaux[(projet.id, "procedures")].chemin
        for procedure in projet.procedures:
            if plan.hotes.get(("procedure", procedure.ref)) == hote and procedure.ref not in plan.procedures:
                place = _Place(dossier, plan.freres[dossier].prendre(segment_de(slug_de(procedure.slug))))
                plan.procedures[procedure.ref] = place
                plan.freres[place.chemin] = Freres()
    if plan.procedures_org:
        plan.freres[plan.procedures_org.chemin] = Freres()
        for procedure in parametres.procedures_org:
            place = _Place(plan.procedures_org.chemin,
                           plan.freres[plan.procedures_org.chemin].prendre(segment_de(slug_de(procedure.slug))))
            plan.procedures[procedure.ref] = place
            plan.freres[place.chemin] = Freres()
    return plan


def _cibles(projet: Optional[Projet], projets: list[Projet], plan: _Plan) -> Cibles:
    """Ce que les liens d'un corps peuvent viser ; sans projet (procédures de l'org) : rien de local."""
    cibles = Cibles(hote=projet.hote if projet else next((p.hote for p in projets if p.hote), None))
    for autre in projets:
        table = cibles.titres_locaux if projet is not None and autre.id == projet.id else cibles.titres_globaux
        for page in autre.pages:
            place = plan.pages[(autre.id, page.id)]
            table.setdefault(titre_normalise(page.titre), []).append(place.chemin)
            cibles.docs[page.id] = place.chemin
        for tableau in autre.tableaux:
            if tableau.ns_id in plan.tableaux:
                cibles.tableaux[tableau.ns_id] = plan.tableaux[tableau.ns_id].chemin
                cibles.noms_tableaux.setdefault(tableau.nom, plan.tableaux[tableau.ns_id].chemin)
    for slot, (genre, ns) in (projet.slots if projet else {}).items():
        if genre == "tableau" and ns in plan.tableaux:
            cibles.slots[slot] = plan.tableaux[ns].chemin
    return cibles


# ── Fichiers bruts ────────────────────────────────────────────────────────────

def dossier_de_projet(projet: Projet) -> str:
    """Le dossier des fichiers bruts d'un projet : `<id>-<slug-du-projet>`."""
    return f"{projet.id}-{slug_de(projet.nom).replace('_', '-') or 'projet'}"


def fichiers_prevus(projet: Projet) -> list[FichierPrevu]:
    """Chaque fichier sous un nom unique dans le dossier du projet, sans égard à la casse."""
    pris: set[str] = set()
    prevus = []
    for fichier in sorted(projet.fichiers, key=lambda f: (f.nom.casefold(), f.id)):
        nom = nom_de_fichier(fichier.nom)
        base, point, extension = nom.rpartition(".") if "." in nom.lstrip(".") else (nom, "", "")
        rang = 2
        while nom.casefold() in pris:
            nom = f"{base} ({rang}){point}{extension}"
            rang += 1
        pris.add(nom.casefold())
        prevus.append(FichierPrevu(projet.id, fichier, f"{dossier_de_projet(projet)}/{nom}"))
    return prevus


def _listes(elements: list[str]) -> list[str]:
    """Des éléments de liste, par listes d'au plus `_PAR_LISTE` éléments."""
    sortie: list[str] = []
    for rang, element in enumerate(elements):
        if rang and rang % _PAR_LISTE == 0:
            sortie += ["", "Suite de la liste.", ""]
        sortie.append(element)
    return sortie


def _fichiers_md(prevus: list[FichierPrevu], racine: Optional[str]) -> str:
    lieu = f"sous `{racine.rstrip('/')}/`" if racine else "sous la racine des fichiers"
    elements = []
    for prevu in prevus:
        f = prevu.fichier
        chemin = f"{racine.rstrip('/')}/{prevu.chemin}" if racine else prevu.chemin
        detail = " — ".join(x for x in (f.titre, f.description) if x)
        elements.append(f"- `{chemin}` ({f.taille} octets, {f.mime or 'type inconnu'})"
                        + (f" : {_une_ligne(detail, 500)}" if detail else ""))
    return "\n".join([f"Les fichiers bruts du projet dans oto 1. Ils ne sont pas dans cet espace : "
                      f"chacun est déposé à l'emplacement indiqué, {lieu}.", "", *_listes(elements)])


# ── Passe 2 : les entrées ─────────────────────────────────────────────────────

def _lien(chemin: str, libelle: str) -> str:
    return f"[[{chemin}|{_une_ligne(libelle, TITRE_MAX).replace(']]', '] ]')}]]"


class _Ecriture:
    """La passe 2 : les entrées écrites, le rapport tenu."""

    def __init__(self, plan: _Plan, parametres: Parametres, rapport: Rapport):
        self.plan, self.parametres, self.rapport = plan, parametres, rapport
        self.entrees: list[Entree] = []
        self.fichiers: list[FichierPrevu] = []
        self.c = rapport.comptes

    def ajouter(self, nom: str, texte: str, genre: str) -> None:
        self.entrees.append(Entree(nom, texte))
        self.c["noeud"] += 1
        self.c[genre] += 1

    def page(self, place: _Place, titre: str, resume: Optional[str], corps: str,
             genre: str = "page", procedure: bool = False) -> None:
        """Une page, découpée en sous-pages quand elle ne tient pas dans oto-core."""
        if len(titre) > TITRE_MAX:
            self.c["titre_coupe"] += 1
        morceau = decouper(titre, corps)
        if morceau.enfants:
            self.c["page_decoupee"] += 1
        self._morceau(place, morceau, resume, genre, procedure)

    def _morceau(self, place: _Place, morceau: Morceau, resume: Optional[str], genre: str, procedure: bool) -> None:
        corps = morceau.corps
        if morceau.enfants:
            liens = []
            for enfant in morceau.enfants:
                sous = _Place(place.chemin, self.plan.freres.setdefault(place.chemin, Freres())
                              .prendre(segment_de(slug_de(enfant.titre))))
                self.plan.freres[sous.chemin] = Freres()
                self.c["sous_page_de_decoupe"] += 1
                self._morceau(sous, enfant, None, "page", False)
                liens.append(f"- {_lien(sous.chemin, enfant.titre)}")
            corps = "\n".join([corps.strip(), "", "Cette page a été découpée pour tenir dans oto-core ; "
                               "sa suite, dans l'ordre :", "", *_listes(liens)]).strip()
        self.ajouter(place.md, page_md(morceau.titre, resume, corps, procedure), genre)

    def _ailleurs(self, genre: str, ref: str, libelle: str, projet: Projet) -> str:
        """La ligne d'un objet que le projet lie, posé chez un autre projet."""
        hote = self.plan.hotes[(genre, ref)]
        place = self.plan.tableaux.get(int(ref)) if genre == "tableau" else self.plan.procedures.get(ref)
        if place is not None:
            self.c[f"{genre}_lie_par_lien"] += 1
            return f"- {_lien(place.chemin, libelle)}"
        self.c[f"{genre}_dans_un_autre_espace"] += 1
        self.rapport.laisser("partage_entre_espaces", projet=projet.id, genre=genre, cible=ref,
                             hote=hote.projet_id, espace_hote=hote.espace)
        return f"- {_une_ligne(libelle, TITRE_MAX)} : posé dans l'espace « {hote.espace} »"

    def _page_de_dossier(self, place: _Place, titre: str, resume: str, ailleurs: list[str]) -> None:
        corps = "\n".join(["Liés à ce projet et posés sous un autre projet :", "", *_listes(ailleurs)]) if ailleurs else ""
        self.ajouter(place.md, page_md(titre, resume, corps), "dossier")

    def tableaux(self, projet: Projet, cibles: Cibles) -> None:
        poses, ailleurs = [], []
        for tableau in projet.tableaux:
            if self.parametres.tableau_exclu(tableau.ns_id, tableau.nom):
                self.rapport.laisser("tableau_exclu", projet=projet.id, tableau=tableau.ns_id)
            elif self.plan.hotes[("tableau", str(tableau.ns_id))].projet_id == projet.id:
                poses.append(tableau)
            else:
                ailleurs.append(self._ailleurs("tableau", str(tableau.ns_id), tableau.libelle or tableau.nom, projet))
        if poses or ailleurs:
            self._page_de_dossier(self.plan.speciaux[(projet.id, "tableaux")], "Tableaux",
                                  "Les tableaux liés au projet dans oto 1.", ailleurs)
        for tableau in poses:
            if tableau.partage:
                self.c["tableau_lie_ailleurs"] += 1
            if not tableau.lignes:
                self.rapport.laisser("tableau_vide", projet=projet.id, tableau=tableau.ns_id)
                continue
            place = self.plan.tableaux[tableau.ns_id]
            texte, motif = tableau_csv(tableau, self.c, projet.hote, self._deposeur(place, tableau, cibles))
            if texte is None:
                self.rapport.bloquer(motif, projet=projet.id, tableau=tableau.ns_id, lignes=len(tableau.lignes))
                continue
            self.ajouter(f"{place.dossier}/{place.nom_fichier}", texte, "tableau")

    def _deposeur(self, place: _Place, tableau: Tableau, cibles: Cibles) -> Callable[[str, str, str], str]:
        """Les cellules longues d'un tableau, chacune en page sous `<tableau>_cellules/`."""
        dossier: list[_Place] = []

        def deposer(colonne: str, ligne: str, texte: str) -> str:
            if not dossier:
                dossier.append(_Place(place.dossier, self.plan.freres[place.dossier].prendre(f"{place.segment}_cellules")))
                self.plan.freres[dossier[0].chemin] = Freres()
                self.ajouter(dossier[0].md, page_md(f"Cellules longues — {tableau.libelle or tableau.nom}",
                                                    "Le texte entier des cellules trop longues pour un tableau.", ""),
                             "dossier")
            titre = f"{colonne} — {ligne}"
            page = _Place(dossier[0].chemin, self.plan.freres[dossier[0].chemin].prendre(segment_de(slug_de(titre))))
            self.plan.freres[page.chemin] = Freres()
            self.page(page, titre, None, reecrire(texte, cibles, self.c))
            return _lien(page.chemin, f"texte complet ({len(texte)} caractères)")

        return deposer

    def procedures(self, projet: Projet, cibles: Cibles) -> None:
        poses, ailleurs = [], []
        for procedure in projet.procedures:
            if self.plan.hotes[("procedure", procedure.ref)].projet_id == projet.id:
                poses.append(procedure)
            else:
                ailleurs.append(self._ailleurs("procedure", procedure.ref, procedure.titre, projet))
        if poses or ailleurs:
            self._page_de_dossier(self.plan.speciaux[(projet.id, "procedures")], "Procédures",
                                  "Les procédures liées au projet dans oto 1.", ailleurs)
        for procedure in poses:
            if procedure.partage:
                self.c["procedure_liee_ailleurs"] += 1
            self.page(self.plan.procedures[procedure.ref], procedure.titre, procedure.description,
                      reecrire(procedure.corps, cibles, self.c), genre="procedure", procedure=True)

    def procedures_org(self, cibles: Cibles) -> None:
        self.ajouter(self.plan.procedures_org.md,
                     page_md("Procédures", "Les procédures de l'org qu'aucun projet ne lie.", ""), "dossier")
        for procedure in self.parametres.procedures_org:
            self.c["procedure_org_non_liee"] += 1
            self.page(self.plan.procedures[procedure.ref], procedure.titre, procedure.description,
                      reecrire(procedure.corps, cibles, self.c), genre="procedure", procedure=True)


def convertir(projets: list[Projet], rapport: Rapport, parametres: Optional[Parametres] = None) -> Arbre:
    """L'arbre d'un espace ; le rapport reçoit chaque issue."""
    parametres = parametres or Parametres()
    plan = _planifier(projets, parametres, rapport)
    ecriture = _Ecriture(plan, parametres, rapport)
    rapport.espace = parametres.espace
    for projet in projets:
        rapport.projets.append(projet.id)
        cibles = _cibles(projet, projets, plan)
        ecriture.page(plan.racines[projet.id], projet.nom, None, reecrire(projet.brief, cibles, ecriture.c),
                      genre="dossier")
        pages = {p.id: p for p in projet.pages}
        for (pid, page_id), place in plan.pages.items():
            if pid != projet.id:
                continue
            page = pages[page_id]
            ecriture.page(place, page.titre, page.description, reecrire(page.corps, cibles, ecriture.c))
            ecriture.c[f"page_{page.genre}"] += 1
            if plan.enfants.get((projet.id, page.id)):
                ecriture.c["page_a_enfants"] += 1
        ecriture.tableaux(projet, cibles)
        ecriture.procedures(projet, cibles)
        if projet.fichiers:
            prevus = fichiers_prevus(projet)
            ecriture.fichiers.extend(prevus)
            ecriture.page(plan.speciaux[(projet.id, "fichiers_du_projet")], "Fichiers du projet",
                          "L'inventaire des fichiers bruts du projet dans oto 1.",
                          _fichiers_md(prevus, parametres.racine_fichiers))
            ecriture.c["fichier_inventorie"] += len(prevus)
            ecriture.c["octets_fichiers_inventories"] += sum(f.taille for f in projet.fichiers)
        for lien in projet.liens_morts:
            rapport.laisser("lien_mort", projet=projet.id, cible=lien)
        for lien in projet.liens_sans_equivalent:
            rapport.laisser("lien_sans_equivalent", projet=projet.id, cible=lien)
        for partage in projet.partages:
            rapport.partage_perdu(projet.id, partage)
        for ns in projet.tableaux_exclus:
            rapport.laisser("tableau_exclu", projet=projet.id, tableau=ns)
        if not projet.partages_lus:
            rapport.laisser("partages_non_lus", projet=projet.id)
    if plan.procedures_org:
        ecriture.procedures_org(_cibles(None, projets, plan))
    return Arbre(ecriture.entrees, ecriture.fichiers)
