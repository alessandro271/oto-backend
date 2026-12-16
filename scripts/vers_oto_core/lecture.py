"""Lire un projet : les réponses d'une source, ramenées au modèle.

Deux sources, une seule forme de réponses (celles de la face MCP, que la face REST sert à
l'identique pour les mêmes capacités) :

- `LectureInstantane` : un dossier où l'appelant a déposé les réponses qu'il a lues
  lui-même, par ses outils et sous ses droits — `projet.json` (`oto_project op=get
  include=["procedures"]`), `docs-*.json` (`oto_doc op=list fields=["*"]`, pages de
  travail et sources), `files.json` (`oto_project_files op=list`), et pour chaque
  tableau lié `schema-<n>.json` (`data_get_schema`) et `rows-<n>*.json` (`data_rows
  layers="nested" empties="sentinel"`, une page par fichier) ;
- `LectureRest` : la face REST, sous un jeton que l'appelant passe par une variable
  d'environnement qu'il nomme. Le script ne lit aucun fichier de secrets, et la classe
  n'appelle que des lectures (`_LECTURES`) : une route ou une opération hors de cette
  liste lève avant toute requête.

Une réponse incomplète lève (`LectureIncomplete`) : un tableau lié dont le schéma ou les
lignes manquent n'est jamais converti vide en silence.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .modele import Fichier, Page, Procedure, Projet, Tableau


class LectureIncomplete(Exception):
    """La source ne rend pas ce que la conversion exige : rien n'est converti."""


# ── Normalisation ─────────────────────────────────────────────────────────────

def recoller(valeur: Any) -> Any:
    """Une réponse du canal texte MCP coupe une longue chaîne en `{"_chunks": [...]}` :
    la chaîne d'origine est leur concaténation. Appliqué partout, en profondeur."""
    if isinstance(valeur, dict):
        if "_chunks" in valeur and isinstance(valeur["_chunks"], list):
            return "".join(str(morceau) for morceau in valeur["_chunks"])
        return {cle: recoller(v) for cle, v in valeur.items()}
    if isinstance(valeur, list):
        return [recoller(v) for v in valeur]
    return valeur


def _hote(url: Optional[str]) -> Optional[str]:
    """L'hôte du tableau de bord, lu dans l'adresse du projet (`https://<hôte>/projects/<id>`)."""
    if not url:
        return None
    return urllib.parse.urlsplit(url).hostname


# ── Réponses → modèle ─────────────────────────────────────────────────────────

def projet_depuis(projet: dict, docs: list[dict], fichiers: list[dict],
                  tableaux: dict[int, tuple[dict, list[dict]]]) -> Projet:
    """Le modèle d'un projet, depuis les réponses brutes de la source.

    `tableaux` : pour chaque tableau lié et vivant, `(réponse du schéma, lignes)`.
    """
    projet = recoller(projet)
    morts = {str(m.get("target_ref")) for m in (projet.get("audit") or {}).get("dead_links") or []
             if m.get("target_type") == "tableau"}
    liens_morts: list[str] = []
    sans_equivalent: list[str] = []
    slots: dict[str, tuple[str, int]] = {}
    lus: list[Tableau] = []
    partages: dict[str, bool] = {}
    for lien in projet.get("links") or []:
        genre, cible = lien.get("target_type"), str(lien.get("target_ref"))
        if genre == "procedure":
            partages[cible] = bool(lien.get("cross_project"))
            continue
        if genre != "tableau":
            sans_equivalent.append(f"{genre}:{cible}")
            continue
        ns = lien.get("datastore_id")
        if cible in morts or ns is None:
            liens_morts.append(f"tableau:{cible}")
            continue
        if ns not in tableaux:
            raise LectureIncomplete(f"tableau {ns} lié au projet {projet.get('id')} : schéma ou lignes absents de la source")
        reponse_schema, lignes = tableaux[ns]
        schema = recoller(reponse_schema).get("schema") or {}
        if lien.get("slot"):
            slots[lien["slot"]] = ("tableau", ns)
        lus.append(Tableau(
            ns_id=ns,
            nom=str(lien.get("datastore") or reponse_schema.get("datastore") or ns),
            libelle=lien.get("label"),
            slot=lien.get("slot"),
            cle=schema.get("key"),
            champs=list(schema.get("fields") or []),
            lignes=recoller(lignes),
            partage=bool(lien.get("cross_project")),
        ))
    procedures = [
        Procedure(ref=str(p["ref"]), slug=p["slug"], titre=p.get("title") or p["slug"],
                  description=p.get("description"), version=p.get("version"),
                  corps=p.get("body_md") or "", partage=partages.get(str(p["ref"]), False))
        for p in projet.get("procedures") or []
    ]
    manquantes = set(partages) - {p.ref for p in procedures}
    if manquantes:
        raise LectureIncomplete(f"procédures liées sans corps dans la source : {sorted(manquantes)}")
    if any("body_md" not in d for d in docs):
        raise LectureIncomplete("une page de la source est servie sans son corps (lister avec fields=[\"*\"])")
    # La liste de travail garde les sources ancêtres d'une page de travail, que la liste
    # des sources rend aussi : une page n'est prise qu'une fois.
    uniques = {d["id"]: d for d in reversed(recoller(docs))}
    pages = [
        Page(id=d["id"], parent_id=d.get("parent_id"), titre=d.get("title") or "",
             genre=d.get("kind") or "doc", description=d.get("description"),
             position=d.get("position"), corps=d.get("body_md") or "")
        for d in reversed(list(uniques.values()))
    ]
    return Projet(
        id=projet["id"], nom=projet.get("name") or f"Projet {projet['id']}",
        brief=projet.get("brief_md") or "", hote=_hote(projet.get("url")),
        pages=pages,
        fichiers=[Fichier(id=f["id"], nom=f.get("filename") or str(f["id"]), mime=f.get("mime") or "",
                          taille=int(f.get("size_bytes") or 0), titre=f.get("title"),
                          description=f.get("description"))
                  for f in recoller(fichiers)],
        tableaux=lus, procedures=procedures,
        liens_morts=liens_morts, liens_sans_equivalent=sans_equivalent, slots=slots,
    )


def _ns_des_tableaux(projet: dict) -> list[int]:
    """Les tableaux vivants qu'un projet lie : ceux dont la source donne le numéro."""
    morts = {str(m.get("target_ref")) for m in (projet.get("audit") or {}).get("dead_links") or []}
    return [lien["datastore_id"] for lien in projet.get("links") or []
            if lien.get("target_type") == "tableau" and lien.get("datastore_id") is not None
            and str(lien.get("target_ref")) not in morts]


# ── Instantané sur disque ─────────────────────────────────────────────────────

class LectureInstantane:
    """Les réponses que l'appelant a déposées dans `dossier` (voir le docstring du module)."""

    def __init__(self, dossier: Path):
        self.dossier = Path(dossier)

    def _json(self, nom: str) -> Any:
        chemin = self.dossier / nom
        if not chemin.is_file():
            raise LectureIncomplete(f"{nom} absent de l'instantané {self.dossier}")
        return json.loads(chemin.read_text(encoding="utf-8"))

    def lire(self, projet_id: int) -> Projet:
        projet = self._json("projet.json")
        if projet.get("id") != projet_id:
            raise LectureIncomplete(f"l'instantané porte le projet {projet.get('id')}, pas {projet_id}")
        docs: list[dict] = []
        noms_docs = sorted(p.name for p in self.dossier.glob("docs-*.json"))
        if not noms_docs:
            raise LectureIncomplete("aucun docs-*.json dans l'instantané")
        for nom in noms_docs:
            docs.extend(self._json(nom)["docs"])
        tableaux: dict[int, tuple[dict, list[dict]]] = {}
        for ns in _ns_des_tableaux(projet):
            pages = sorted(self.dossier.glob(f"rows-{ns}.json")) + sorted(self.dossier.glob(f"rows-{ns}-*.json"))
            if not pages:
                raise LectureIncomplete(f"rows-{ns}.json absent de l'instantané")
            lignes = [ligne for page in pages for ligne in json.loads(page.read_text(encoding="utf-8"))["rows"]]
            tableaux[ns] = (self._json(f"schema-{ns}.json"), lignes)
        return projet_depuis(projet, docs, self._json("files.json")["files"], tableaux)


# ── Face REST, lecture seule ──────────────────────────────────────────────────

# Les seules requêtes que `LectureRest` émet : (verbe, gabarit de chemin, opérations admises).
_LECTURES: tuple[tuple[str, re.Pattern[str], frozenset[str] | None], ...] = (
    ("POST", re.compile(r"^/api/me/projects$"), frozenset({"get"})),
    ("POST", re.compile(r"^/api/me/docs$"), frozenset({"list"})),
    ("GET", re.compile(r"^/api/me/projects/\d+/files$"), None),
    ("GET", re.compile(r"^/api/datastores/\d+/schema$"), None),
    ("GET", re.compile(r"^/api/datastores/\d+/rows$"), None),
)

_PAGE = 200


class LectureRest:
    """La face REST d'une instance, sous le jeton de l'appelant, en lecture seule.

    `jeton` est passé par l'appelant (le CLI le prend dans la variable d'environnement
    qu'on lui nomme) ; il ne paraît dans aucun message d'erreur.
    """

    def __init__(self, base: str, org: int, jeton: str, ouvrir=urllib.request.urlopen):
        if not jeton:
            raise LectureIncomplete("jeton vide : la lecture REST exige le jeton de l'appelant")
        self.base = base.rstrip("/")
        self.org = org
        self._jeton = jeton
        self._ouvrir = ouvrir

    def _appel(self, verbe: str, chemin: str, *, requete: Optional[dict] = None,
               corps: Optional[dict] = None) -> Any:
        admis = next((ops for v, motif, ops in _LECTURES if v == verbe and motif.match(chemin)), False)
        if admis is False:
            raise PermissionError(f"{verbe} {chemin} n'est pas une lecture admise")
        if admis is not None and (corps or {}).get("op") not in admis:
            raise PermissionError(f"{verbe} {chemin} op={(corps or {}).get('op')} n'est pas une lecture admise")
        url = self.base + chemin + (("?" + urllib.parse.urlencode(requete)) if requete else "")
        donnees = json.dumps(corps).encode() if corps is not None else None
        req = urllib.request.Request(url, data=donnees, method=verbe, headers={
            "Authorization": f"Bearer {self._jeton}", "X-Oto-Org": str(self.org),
            "Accept": "application/json", **({"Content-Type": "application/json"} if donnees else {}),
        })
        try:
            with self._ouvrir(req, timeout=60) as reponse:
                return json.loads(reponse.read().decode("utf-8"))
        except urllib.error.HTTPError as erreur:
            raise LectureIncomplete(f"{verbe} {chemin} : HTTP {erreur.code}") from None

    def _docs(self, projet_id: int) -> list[dict]:
        travail = self._appel("POST", "/api/me/docs", corps={"op": "list", "project_id": projet_id, "fields": ["*"]})
        docs = list(travail["docs"])
        curseur = None
        while True:
            page = self._appel("POST", "/api/me/docs", corps={
                "op": "list", "project_id": projet_id, "kind": "source", "fields": ["*"],
                "limit": _PAGE, **({"cursor": curseur} if curseur else {})})
            docs.extend(page["docs"])
            curseur = page.get("next_cursor")
            if not curseur:
                return docs

    def _fichiers(self, projet_id: int) -> list[dict]:
        fichiers: list[dict] = []
        decalage: Optional[int] = 0
        while decalage is not None:
            page = self._appel("GET", f"/api/me/projects/{projet_id}/files",
                               requete={"limit": _PAGE, "offset": decalage})
            fichiers.extend(page["files"])
            decalage = page.get("next_offset")
        return fichiers

    def _lignes(self, ns: int) -> list[dict]:
        lignes: list[dict] = []
        while True:
            page = self._appel("GET", f"/api/datastores/{ns}/rows", requete={
                "offset": len(lignes), "limit": _PAGE, "layers": "nested", "empties": "sentinel"})
            lignes.extend(page["rows"])
            if not page["rows"] or len(lignes) >= int(page["total"]):
                return lignes

    def lire(self, projet_id: int) -> Projet:
        projet = self._appel("POST", "/api/me/projects", corps={
            "op": "get", "project_id": projet_id, "include": ["procedures"]})
        tableaux = {ns: (self._appel("GET", f"/api/datastores/{ns}/schema"), self._lignes(ns))
                    for ns in _ns_des_tableaux(projet)}
        return projet_depuis(projet, self._docs(projet_id), self._fichiers(projet_id), tableaux)
