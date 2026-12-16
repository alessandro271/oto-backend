"""La correspondance : un ou plusieurs projets d'oto 1 rendus en entrées d'un arbre oto-core.

| oto 1                          | oto-core (ZIP de `node.import_tree`)                       |
|--------------------------------|------------------------------------------------------------|
| projet (nom, brief)            | page racine `<projet>.md` + dossier `<projet>/`            |
| page (doc, note, source)       | page `.md` ; une page à enfants : `<page>.md` + `<page>/`  |
| sous-page (`parent_id`)        | le même arbre, par dossiers                                |
| description (chapô)            | `summary` du frontmatter                                   |
| tableau lié (schéma, lignes)   | `tableaux/<libellé>.csv`, types et clé redéduits à l'import|
| procédure liée                 | `procedures/<slug>.md`, `kind: procedure`                  |
| fichiers bruts                 | page d'inventaire `fichiers_du_projet.md` (octets laissés) |
| liens `[[Titre]]`, adresses    | `[[chemin|libellé]]` ; bloc `oto-data` → `reference`       |

Deux passes : la première pose chaque chemin (tous projets), la seconde écrit les corps,
leurs liens réécrits vers ces chemins. Un tableau ou une procédure lié par plusieurs
projets de la même conversion n'est posé qu'une fois, sous le premier.

Ce que l'import refuserait est dit au rapport (`bloquants`) et n'entre pas dans l'arbre :
un tableau de plus de `LIGNES_MAX` lignes ou `COLONNES_MAX` colonnes, ou dont une cellule
passe `CELLULE_MAX` caractères ; le corps d'une page de plus de `PAGE_MAX` caractères (la
page part vide, pour que ses sous-pages gardent leur parent). Un tableau vide est laissé
aussi : l'import ne déduit aucune clé sans ligne.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .chemins import Freres, segment_de, slug_de
from .liens import Cibles, reecrire, titre_normalise
from .modele import Page, Projet, Tableau
from .rapport import Rapport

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


@dataclass
class Entree:
    """Un fichier de l'arbre : son nom dans le ZIP et son texte."""
    nom: str
    texte: str


@dataclass
class _Place:
    """Où va un objet : son dossier dans le ZIP, son segment, et son chemin d'arrivée."""
    dossier: str
    segment: str
    nom_fichier: str

    @property
    def chemin(self) -> str:
        return f"{self.dossier}/{self.segment}" if self.dossier else self.segment


@dataclass
class _Plan:
    racines: dict[int, _Place] = field(default_factory=dict)
    pages: dict[tuple[int, int], _Place] = field(default_factory=dict)
    enfants: dict[tuple[int, Optional[int]], list[Page]] = field(default_factory=dict)
    tableaux: dict[int, _Place] = field(default_factory=dict)
    procedures: dict[str, _Place] = field(default_factory=dict)
    speciaux: dict[tuple[int, str], _Place] = field(default_factory=dict)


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


def tableau_csv(tableau: Tableau, comptes: Counter, hote: Optional[str] = None) -> tuple[Optional[str], Optional[str]]:
    """Le CSV d'un tableau, colonne clé en tête, ou `(None, motif)` si l'import le refuserait.

    Une cellule qui porte une adresse d'oto 1 reste telle quelle (l'import ne recolle une
    cellule que si elle vaut un chemin) : elle est comptée, à recoller après l'import."""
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
    if cles and all(cles) and len(set(cles)) == len(cles):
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
    if any(len(v) > CELLULE_MAX for ligne in lignes for v in ligne):
        return None, "cellule_trop_longue"
    comptes["ligne"] += len(lignes)
    comptes["colonne"] += len(colonnes)
    return _csv(colonnes, lignes), None


# ── Passe 1 : les chemins ─────────────────────────────────────────────────────

def _ordre(page: Page) -> tuple:
    return (page.position is None, page.position or 0, titre_normalise(page.titre), page.id)


def _planifier(projets: list[Projet], rapport: Rapport) -> _Plan:
    plan = _Plan()
    racines = Freres()
    for projet in projets:
        segment = racines.prendre(segment_de(slug_de(projet.nom)))
        plan.racines[projet.id] = _Place("", segment, f"{segment}.md")
        racine = segment
        freres_racine = Freres()
        for special in ("tableaux", "procedures", "fichiers_du_projet"):
            plan.speciaux[(projet.id, special)] = _Place(racine, freres_racine.prendre(special), "")
        ids = {p.id for p in projet.pages}
        for page in projet.pages:
            parent = page.parent_id if page.parent_id in ids else None
            if page.parent_id is not None and parent is None:
                rapport.comptes["page_parent_absent"] += 1
            plan.enfants.setdefault((projet.id, parent), []).append(page)
        for groupe in plan.enfants.values():
            groupe.sort(key=_ordre)

        def poser(parent: Optional[int], dossier: str, freres: Freres) -> None:
            for page in plan.enfants.get((projet.id, parent), []):
                seg = freres.prendre(segment_de(slug_de(page.titre)))
                plan.pages[(projet.id, page.id)] = _Place(dossier, seg, f"{seg}.md")
                poser(page.id, f"{dossier}/{seg}", Freres())

        poser(None, racine, freres_racine)
        freres_tableaux = Freres()
        for tableau in projet.tableaux:
            if tableau.ns_id in plan.tableaux:
                rapport.comptes["tableau_deja_pose"] += 1
                continue
            nom, seg = freres_tableaux.prendre_titre(tableau.libelle or tableau.nom)
            plan.tableaux[tableau.ns_id] = _Place(plan.speciaux[(projet.id, "tableaux")].chemin, seg, f"{nom}.csv")
        freres_procedures = Freres()
        for procedure in projet.procedures:
            if procedure.ref in plan.procedures:
                rapport.comptes["procedure_deja_posee"] += 1
                continue
            seg = freres_procedures.prendre(segment_de(slug_de(procedure.slug)))
            plan.procedures[procedure.ref] = _Place(plan.speciaux[(projet.id, "procedures")].chemin, seg, f"{seg}.md")
    return plan


def _cibles(projet: Projet, projets: list[Projet], plan: _Plan) -> Cibles:
    cibles = Cibles(hote=projet.hote)
    for autre in projets:
        table = cibles.titres_locaux if autre.id == projet.id else cibles.titres_globaux
        for page in autre.pages:
            place = plan.pages[(autre.id, page.id)]
            table.setdefault(titre_normalise(page.titre), []).append(place.chemin)
            cibles.docs[page.id] = place.chemin
        for tableau in autre.tableaux:
            cibles.tableaux[tableau.ns_id] = plan.tableaux[tableau.ns_id].chemin
            cibles.noms_tableaux.setdefault(tableau.nom, plan.tableaux[tableau.ns_id].chemin)
    for slot, (genre, ns) in projet.slots.items():
        if genre == "tableau" and ns in plan.tableaux:
            cibles.slots[slot] = plan.tableaux[ns].chemin
    return cibles


# ── Passe 2 : les entrées ─────────────────────────────────────────────────────

def _fichiers_md(projet: Projet) -> str:
    """L'inventaire des fichiers bruts, par listes de 400 (oto-core borne une liste à 500 éléments)."""
    lignes = ["Les fichiers bruts du projet dans oto 1. Leurs octets n'ont pas été transférés : "
              "les joindre aux pages qui les citent.", ""]
    for rang, fichier in enumerate(sorted(projet.fichiers, key=lambda f: f.nom.casefold())):
        if rang and rang % 400 == 0:
            lignes += ["", "Suite de l'inventaire.", ""]
        detail = " — ".join(x for x in (fichier.titre, fichier.description) if x)
        lignes.append(f"- `{fichier.nom}` ({fichier.taille} octets, {fichier.mime or 'type inconnu'})"
                      + (f" : {_une_ligne(detail, 500)}" if detail else ""))
    return "\n".join(lignes)


def convertir(projets: list[Projet], rapport: Rapport) -> list[Entree]:
    """Les entrées de l'arbre, parents avant enfants ; le rapport reçoit chaque issue."""
    plan = _planifier(projets, rapport)
    entrees: list[Entree] = []
    c = rapport.comptes

    def ajouter(nom: str, texte: str, genre: str) -> None:
        entrees.append(Entree(nom, texte))
        c["noeud"] += 1
        c[genre] += 1

    poses_tableaux: set[int] = set()
    poses_procedures: set[str] = set()
    for projet in projets:
        rapport.projets.append(projet.id)
        cibles = _cibles(projet, projets, plan)
        racine = plan.racines[projet.id]
        ajouter(racine.nom_fichier, page_md(projet.nom, None, reecrire(projet.brief, cibles, c)), "dossier")
        for (pid, page_id), place in plan.pages.items():
            if pid != projet.id:
                continue
            page = next(p for p in projet.pages if p.id == page_id)
            corps = reecrire(page.corps, cibles, c)
            if len(corps) > PAGE_MAX:
                rapport.bloquer("page_trop_longue", projet=projet.id, page=page.id, caracteres=len(corps))
                corps = ""
            if len(page.titre) > TITRE_MAX:
                c["titre_coupe"] += 1
            a_enfants = bool(plan.enfants.get((projet.id, page.id)))
            ajouter(f"{place.dossier}/{place.nom_fichier}", page_md(page.titre, page.description, corps),
                    "page")
            c[f"page_{page.genre}"] += 1
            if a_enfants:
                c["page_a_enfants"] += 1
        tableaux = [t for t in projet.tableaux if t.ns_id not in poses_tableaux]
        if tableaux:
            dossier = plan.speciaux[(projet.id, "tableaux")]
            ajouter(f"{dossier.dossier}/{dossier.segment}.md",
                    page_md("Tableaux", "Les tableaux liés au projet dans oto 1.", ""), "dossier")
        for tableau in tableaux:
            poses_tableaux.add(tableau.ns_id)
            if tableau.partage:
                c["tableau_lie_ailleurs"] += 1
            if not tableau.lignes:
                rapport.laisser("tableau_vide", projet=projet.id, tableau=tableau.ns_id)
                continue
            texte, motif = tableau_csv(tableau, c, projet.hote)
            if texte is None:
                rapport.bloquer(motif, projet=projet.id, tableau=tableau.ns_id, lignes=len(tableau.lignes))
                continue
            place = plan.tableaux[tableau.ns_id]
            ajouter(f"{place.dossier}/{place.nom_fichier}", texte, "tableau")
        procedures = [p for p in projet.procedures if p.ref not in poses_procedures]
        if procedures:
            dossier = plan.speciaux[(projet.id, "procedures")]
            ajouter(f"{dossier.dossier}/{dossier.segment}.md",
                    page_md("Procédures", "Les procédures liées au projet dans oto 1.", ""), "dossier")
        for procedure in procedures:
            poses_procedures.add(procedure.ref)
            if procedure.partage:
                c["procedure_liee_ailleurs"] += 1
            place = plan.procedures[procedure.ref]
            corps = reecrire(procedure.corps, cibles, c)
            ajouter(f"{place.dossier}/{place.nom_fichier}",
                    page_md(procedure.titre, procedure.description, corps, procedure=True), "procedure")
        if projet.fichiers:
            place = plan.speciaux[(projet.id, "fichiers_du_projet")]
            ajouter(f"{place.dossier}/{place.segment}.md",
                    page_md("Fichiers du projet", "L'inventaire des fichiers bruts du projet dans oto 1.",
                            _fichiers_md(projet)), "page")
            c["fichier_laisse"] += len(projet.fichiers)
            c["octets_fichiers_laisses"] += sum(f.taille for f in projet.fichiers)
        for lien in projet.liens_morts:
            rapport.laisser("lien_mort", projet=projet.id, cible=lien)
        for lien in projet.liens_sans_equivalent:
            rapport.laisser("lien_sans_equivalent", projet=projet.id, cible=lien)
    return entrees
