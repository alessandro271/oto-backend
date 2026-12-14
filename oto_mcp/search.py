"""Recherche transverse « retrouver » (lot 3, Ship 1) — l'orchestrateur.

UNE capacité, un seul chemin de code (MCP `oto_search`, REST `/api/me/search`,
et la popup/page du dashboard par-dessus) : chaque source (pages, briefs,
procédures, guides, tableaux, fichiers, connecteurs) est interrogée avec SON
prédicat d'accès, puis fusion **RRF par rang (k=60)** — pas de comparaison de
scores hétérogènes entre sources.

Invariants (plan lot 3 §4.2) :
- **cherchable ⇔ lisible** : docs/briefs/fichiers scopés `ownership.accessible_
  project_ids` (la factorisation du scoping d'`op=list` — JAMAIS `can_access`,
  cross-org par construction) ; tableaux scopés par les listings datastore
  existants (owners du contexte + grants org/groupe, et le personnel dans l'org perso
  seulement — décision du 28/09/2026) ; procédures = org active ; guides = platform ∪
  org active ∪ user (ce dernier dans l'org perso seulement) ; ma NOTE personnelle et
  ma FICHE profil (12/12/2026) = à moi SEUL, prédicat `sub` dans le SQL, dans toute
  org (elles suivent la personne, comme leur injection au handshake).
- **jamais de LLM au read** ; V1 lexicale (FTS `french` + repli d'accents).
- la source connecteurs (registre en mémoire) est INJECTÉE par la capacité
  (`connectors_catalog`) — ce module ne remonte pas dans la couche adaptateur ;
- la source apps aussi (`apps_catalog`) : les apps que la LISTE des apps de l'org rend
  (`capabilities/apps._org_list` — mêmes seams que la liste des projets), matchées
  en mémoire sur leur titre.

Les sources brutes d'un projet (`docs.kind='source'`) sont un genre À PART, `source`,
parcouru seulement quand on le demande (`KINDS_A_LA_DEMANDE`) ; `page` ne couvre que les
pages de travail (`doc`, `note`), au lexical comme au sémantique. Sans `source` demandé,
une réponse dont le périmètre en porte le dit (`sources_skipped`, `hint_sources`).

Deux familles de hits : **passages** (prose — page/brief/procedure/guide + ligne de
datastore, avec fragment surligné) et **conteneurs** (tableau/fichier/connecteur —
nom+description, pas d'aperçu). La **ligne** (#67 V2.1) est hybride : un enregistrement
de datastore (`ref={ns_id, row_id}`) matché sur son contenu, rendu avec un fragment
comme la prose. Forme : `{kind, ref, title, description?, passage?, project_id?,
project_name?, updated_at?, matched_by:'lexical', origin_org_id, other_org}` — les deux
derniers sur TOUT hit : l'org où vit l'objet, et s'il vit dans une autre org que l'org
active (`None` = inconnue), cf. `_stamp_origins` et ADR 0071.
"""
from __future__ import annotations

import contextvars
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Callable, Optional, Union

from . import db, org_origin, ownership

logger = logging.getLogger(__name__)

_RRF_K = 60
# Fraîcheur (12/12/2026) : après la fusion RRF, le score d'un hit est multiplié par un
# facteur tiré de son `updated_at` — décroissance exponentielle de demi-vie
# `FRAICHEUR_DEMI_VIE_JOURS`, jamais sous `FRAICHEUR_PLANCHER` (une page de référence
# ancienne doit encore sortir) — puis par `BONUS_VERIFIEE` quand la page a été relue
# (`verified_at`) depuis sa dernière écriture. Un hit sans date (tableau, connecteur)
# garde le facteur 1. Pas de reranker : aucun fournisseur de rerank n'est branché, et
# la recherche ne fait aucun appel de modèle de plus que l'embedding de la requête —
# un reranker se brancherait ICI, sur `ordered`, avant la coupe.
FRAICHEUR_DEMI_VIE_JOURS = 180.0
FRAICHEUR_PLANCHER = 0.6
# Les skills et les guides sont des règles stables : leur âge ne dit rien de leur
# justesse, ils ne déclinent jamais (« procédure d'abord »).
FRAICHEUR_EXEMPTES = frozenset({"procedure", "guide"})
BONUS_VERIFIEE = 1.2
# Note et fiche : une source d'UNE ligne, donc toujours au premier rang dès qu'elle
# passe le seuil — un seuil plus serré que les 0,6 des autres sources, pour qu'elles
# ne sortent pas à chaque recherche. Non calibré sur de vrais vecteurs (décision ouverte).
MOI_DISTANCE_MAX = 0.5
KINDS = ("page", "brief", "procedure", "guide", "tableau", "ligne", "fichier", "connecteur",
         "app", "profil")
# Les genres parcourus SEULEMENT quand on les demande (`kinds`), jamais par défaut :
# `source` = les sources brutes d'un projet (`docs.kind='source'` : transcriptions,
# imports), versées en continu et en nombre — elles noieraient les pages de travail
# (`page` = `doc` et `note`). Quand le périmètre en porte et qu'on ne les a pas
# demandées, la réponse le DIT (`sources_skipped`) : jamais un silence.
KINDS_A_LA_DEMANDE = ("source",)
GENRES = KINDS + KINDS_A_LA_DEMANDE

# Repli d'accents côté Python (miroir de db.projects._fold) — pour les sources
# matchées en mémoire (tableaux, connecteurs).
_ACCENTS = "àâäáãéèêëïîíôöóòõùûüúçñýÿÀÂÄÁÃÉÈÊËÏÎÍÔÖÓÒÕÙÛÜÚÇÑÝŸ"
_PLAIN = "aaaaaeeeeiiiooooouuuucnyyAAAAAEEEEIIIOOOOOUUUUCNYY"
_FOLD = str.maketrans(_ACCENTS, _PLAIN)


def fold(s: str) -> str:
    """Repli accents+casse — LA règle du produit pour tout matching en mémoire.
    Publique parce que le catalogue d'outils (`tool_registry.match`) s'en sert aussi :
    deux replis divergents feraient répondre différemment à « déclaration » selon
    qu'on cherche un tableau ou un outil."""
    return (s or "").translate(_FOLD).lower()


def _headline_ok(h: Optional[str]) -> bool:
    """Le fragment ts_headline porte-t-il un vrai surlignage ? (La 2e tsquery est
    construite de la saisie BRUTE : si le match ne venait que du folding, pas de
    <b> → on n'affiche pas un fragment non pertinent.)"""
    return bool(h) and "<b>" in h


def _pg(vec: list[float]) -> str:
    from .embeddings import to_pg
    return to_pg(vec)


# Sources interrogées EN MÊME TEMPS, au plus. Chacune emprunte une connexion au pool le
# temps de sa requête (une seule, repli compris) : une recherche en tient donc au plus
# ce nombre à la fois, et jamais plus d'un huitième du pool — 3 sur les 24 par défaut,
# de quoi laisser servir les autres appels pendant une rafale de recherches.
SOURCES_EN_PARALLELE_MAX = 4
_PART_DU_POOL = 8

# Le vecteur de la requête : déjà là (une liste), à venir (un appel qui l'attend et le
# rend), ou absent (`None`, recherche lexicale seule).
Vecteur = Union[list[float], Callable[[], Optional[list[float]]], None]


def concurrence() -> int:
    """Combien de sources une recherche interroge à la fois.

    Une : sous une portée de connexion PARTAGÉE (`reuse_connection`,
    `transaction_d_ecriture`), dont toutes les requêtes passent par la même connexion —
    elle ne se partage pas entre threads."""
    if db.connexion_partagee():
        return 1
    return max(1, min(SOURCES_EN_PARALLELE_MAX, db.taille_du_pool() // _PART_DU_POOL))


def _interroger(sources: list[tuple[Callable, Callable, bool]],
                query_embedding: Vecteur) -> list[tuple[list, Callable]]:
    """Joue les sources, `concurrence()` à la fois, et rend `(lignes, mise en forme)`
    dans l'ORDRE des sources — celui de la fusion.

    Les lexicales partent d'abord ; le vecteur de la requête est attendu ENSUITE, pendant
    qu'elles tournent, puis les sémantiques partent. Sans vecteur (`None`), les
    sémantiques ne sont pas jouées, comme avant. Chaque appel tourne dans une copie du
    contexte de l'appelant (bornes de durée d'une portée de lecture comprises). Une
    source qui lève fait lever la recherche, avec son exception : aucun repli."""
    with ThreadPoolExecutor(max_workers=concurrence(),
                            thread_name_prefix="recherche") as pool:
        def lancer(appel: Callable, *args):
            return pool.submit(contextvars.copy_context().run, appel, *args)

        futurs = [None if semantique else lancer(appel)
                  for appel, _, semantique in sources]
        vecteur = query_embedding() if callable(query_embedding) else query_embedding
        if vecteur is not None:
            futurs = [lancer(appel, vecteur) if semantique else f
                      for f, (appel, _, semantique) in zip(futurs, sources)]
        return [(f.result(), to_hit)
                for f, (_, to_hit, _) in zip(futurs, sources) if f is not None]


def _snippet(text: str, cap: int = 160) -> str:
    t = " ".join((text or "").split())
    return t[:cap] + ("…" if len(t) > cap else "")


def search(sub: str, org_id: int, q: str, *,
           scope: str = "org", project_id: Optional[int] = None,
           kinds: Optional[list[str]] = None, limit: int = 20,
           connectors_catalog: Optional[list[dict]] = None,
           query_embedding: Vecteur = None,
           apps_catalog: Optional[list[dict]] = None,
           now: Optional[datetime] = None) -> dict:
    """Le verbe « retrouver ». `scope='project'` restreint à UN projet (déjà validé
    accessible par le caller) ; défaut = tous les projets accessibles de l'org.
    `query_embedding` (fourni par le handler async, hors event loop) active la
    fusion LEXICAL + SÉMANTIQUE des pages par RRF (sinon lexical seul, dégradation
    gracieuse : le sémantique n'est jamais un prérequis). Il peut être À VENIR (un
    appel qui l'attend) : les sources lexicales tournent alors pendant qu'on le calcule.

    Les sources sont interrogées EN PARALLÈLE, à concurrence bornée (`concurrence`),
    et fusionnées dans un ordre fixe : le résultat ne dépend pas de qui finit le
    premier."""
    wanted = set(kinds) if kinds else set(KINDS)
    per_source = min(max(limit, 10), 50)

    if scope == "project" and project_id is not None:
        pids = [int(project_id)]
    else:
        pids = ownership.accessible_project_ids(sub, org_id, want="read")
    # Namespaces du contexte, lus UNE fois par recherche : ils scopent `tableau` ET
    # `ligne` (lexical et sémantique), et leurs propriétaires disent l'org de chaque hit.
    namespaces = (_accessible_namespaces(sub, org_id)
                  if wanted & {"tableau", "ligne"} else [])

    # Les sources, dans l'ORDRE de la fusion : (appel, mise en forme, sémantique ?). Un
    # appel lexical ne prend rien ; un appel sémantique prend le vecteur de la requête.
    # L'ordre compte : à score égal, le RRF garde le premier hit rencontré.
    sources: list[tuple[Callable, Callable, bool]] = []

    def _source(appel: Callable, to_hit: Callable, semantique: bool = False) -> None:
        sources.append((appel, to_hit, semantique))

    # ── passages ────────────────────────────────────────────────────────────
    if "page" in wanted:
        _source(lambda: db.search_docs_fts(q, pids, limit=per_source), lambda r: {
            "kind": "page", "ref": r["id"], "title": r["title"],
            "project_id": r["project_id"], "description": r.get("description") or None,
            "passage": r["headline"] if _headline_ok(r.get("headline")) else None,
            "updated_at": r.get("updated_at"), "verified_at": r.get("verified_at"),
            "matched_by": "lexical"})
        # Sémantique (lot 3) : les pages proches du sens de la requête, fusionnées au
        # lexical par RRF (une page trouvée par les DEUX cumule ses deux rangs → remonte).
        _source(lambda v: db.search_docs_semantic(_pg(v), pids, limit=per_source),
                lambda r: {"kind": "page", "ref": r["id"], "title": r["title"],
                           "project_id": r["project_id"], "description": r.get("description") or None,
                           # Pas de surlignage lexical sur un hit sémantique pur → passage
                           # de repli = début du corps (à défaut, le chapô), pour juger la
                           # pertinence sans ouvrir la page (oto-backend#6).
                           "passage": _snippet(r.get("body_excerpt") or r.get("description") or "") or None,
                           "updated_at": r.get("updated_at"),
                           "verified_at": r.get("verified_at"), "matched_by": "semantic"},
                semantique=True)
    if "brief" in wanted:
        _source(lambda: db.search_project_briefs(q, pids, limit=per_source), lambda r: {
            "kind": "brief", "ref": r["id"], "title": r["name"],
            "project_id": r["id"],
            "passage": r["headline"] if _headline_ok(r.get("headline")) else None,
            "updated_at": r.get("updated_at"), "matched_by": "lexical"})
        # Sémantique sur les briefs (#6 C) — fusionnée au lexical par RRF, comme les pages.
        _source(lambda v: db.search_briefs_semantic(_pg(v), pids, limit=per_source),
                lambda r: {"kind": "brief", "ref": r["id"], "title": r["name"],
                           "project_id": r["id"],
                           "passage": _snippet(r.get("body_excerpt") or "") or None,
                           "updated_at": r.get("updated_at"), "matched_by": "semantic"},
                semantique=True)
    if "procedure" in wanted:
        _source(lambda: db.search_procedures_fts(q, org_id, limit=per_source), lambda r: {
            "kind": "procedure", "ref": r["slug"], "title": r["title"] or r["slug"],
            "description": r.get("description") or None,
            "passage": r["headline"] if _headline_ok(r.get("headline")) else None,
            "updated_at": r.get("updated_at"), "matched_by": "lexical"})
        # Sémantique sur les procédures (12/12/2026) — même périmètre que le lexical.
        _source(lambda v: db.search_procedures_semantic(_pg(v), org_id, limit=per_source),
                lambda r: {"kind": "procedure", "ref": r["slug"],
                           "title": r["title"] or r["slug"],
                           "description": r.get("description") or None,
                           "passage": _snippet(r.get("body_excerpt") or "") or None,
                           "updated_at": r.get("updated_at"), "matched_by": "semantic"},
                semantique=True)
    if "guide" in wanted:
        # Guides PERSONNELS (`owner_type='user'`) : dans l'org perso seulement, comme
        # tout objet personnel d'une liste (décision du 28/09/2026). `None` : aucun.
        guide_sub = sub if ownership.perso_de_la_liste(sub, org_id) else None
        _source(lambda: db.search_guides_fts(q, org_id, guide_sub, limit=per_source), lambda r: {
            "kind": "guide", "ref": {"scope": r["scope"], "slug": r["slug"]},
            "title": r["title"] or r["slug"],
            "description": r.get("description") or None,
            "passage": r["headline"] if _headline_ok(r.get("headline")) else None,
            "updated_at": r.get("updated_at"), "matched_by": "lexical"})
        # Sémantique sur les guides on-demand (#6 C).
        _source(lambda v: db.search_guides_semantic(_pg(v), org_id, guide_sub,
                                                    limit=per_source),
                lambda r: {"kind": "guide", "ref": {"scope": r["scope"], "slug": r["slug"]},
                           "title": r["title"] or r["slug"],
                           "description": r.get("description") or None,
                           "passage": _snippet(r.get("body_excerpt") or "") or None,
                           "updated_at": r.get("updated_at"), "matched_by": "semantic"},
                semantique=True)
    # ── ce qui est à MOI seul : ma note et ma fiche profil (12/12/2026) ────────────
    # Le prédicat de propriété est dans le SQL (`sub` de l'appel), dans toute org : la
    # note et la fiche suivent la personne, injectées à chacune de ses sessions. Jamais
    # dans une recherche bornée à un projet (elles n'appartiennent à aucun).
    moi = scope != "project"
    if "guide" in wanted and moi:
        _source(lambda: db.search_note_fts(q, sub), lambda r: _hit_note(r, "lexical"))
        _source(lambda v: db.search_note_semantic(_pg(v), sub, max_distance=MOI_DISTANCE_MAX),
                lambda r: _hit_note(r, "semantic"), semantique=True)
    if "profil" in wanted and moi:
        _source(lambda: db.search_profile_fts(q, sub), lambda r: _hit_profil(r, "lexical"))
        _source(lambda v: db.search_profile_semantic(_pg(v), sub,
                                                     max_distance=MOI_DISTANCE_MAX),
                lambda r: _hit_profil(r, "semantic"), semantique=True)

    # ── conteneurs ──────────────────────────────────────────────────────────
    if "tableau" in wanted:
        _source(lambda: _match_tableaux(q, namespaces), lambda r: r)
    # ── lignes de datastore (#67 V2.1/V2.2) — le contenu DANS les tableaux ────
    if "ligne" in wanted:
        _source(lambda: _match_rows(q, namespaces), lambda r: r)
        # Sémantique (V2.2) : lignes des namespaces OPT-IN proches du sens de la
        # requête, fusionnées au lexical par RRF (comme les pages).
        _source(lambda v: _match_rows_semantic(namespaces, v), lambda r: r, semantique=True)
    if "fichier" in wanted:
        _source(lambda: db.search_files_meta(q, pids, limit=per_source), lambda r: {
            "kind": "fichier", "ref": r["id"],
            "title": r.get("title") or r["filename"],
            "description": r.get("description") or None,
            "project_id": r["project_id"],
            "updated_at": r.get("created_at"), "matched_by": "lexical"})
        # Le CONTENU du fichier (#298) — jusqu'ici un PDF de trente pages était, pour
        # la recherche, un nom de fichier : mal nommé, introuvable. Source SÉPARÉE
        # parce que le texte vit dans une autre table et qu'un index d'expression ne
        # couvre pas une jointure — mais même `kind` et même `ref`, donc le RRF réunit
        # les deux : un fichier trouvé par son nom ET par son contenu cumule ses rangs
        # et remonte. `matched_by='content'` dit lequel des deux a répondu, et le
        # `passage` porte l'extrait — c'est lui qui montre POURQUOI le fichier sort.
        _source(lambda: db.search_file_contents(q, pids, limit=per_source), lambda r: {
            "kind": "fichier", "ref": r["id"],
            "title": r.get("title") or r["filename"],
            "passage": _snippet(r.get("headline") or "") or None,
            "project_id": r["project_id"],
            "updated_at": r.get("created_at"), "matched_by": "content"})
        # Sémantique sur les fichiers (12/12/2026) : nom, vitrine et DÉBUT du texte (le
        # premier morceau seul est embarqué) — même `kind`/`ref`, le RRF réunit.
        _source(lambda v: db.search_files_semantic(_pg(v), pids, limit=per_source),
                lambda r: {"kind": "fichier", "ref": r["id"],
                           "title": r.get("title") or r["filename"],
                           "passage": _snippet(r.get("body_excerpt") or "") or None,
                           "project_id": r["project_id"],
                           "updated_at": r.get("created_at"), "matched_by": "semantic"},
                semantique=True)
    if "connecteur" in wanted and connectors_catalog:
        _source(lambda: _match_connectors(q, connectors_catalog), lambda r: r)
    if "app" in wanted and apps_catalog:
        _source(lambda: _match_apps(q, apps_catalog), lambda r: r)
    # Les sources brutes, à la demande seulement (`KINDS_A_LA_DEMANDE`), en DERNIER :
    # lexical, et sémantique depuis le 12/12/2026 — elles étaient déjà embarquées par le
    # worker des pages (`docs.embed_dirty`), seule la lecture les ignorait.
    if "source" in wanted:
        _source(lambda: db.search_docs_fts(q, pids, limit=per_source, sources=True),
                _hit_source)
        _source(lambda v: db.search_docs_semantic(_pg(v), pids, limit=per_source,
                                                  sources=True),
                lambda r: _hit_source(r, "semantic"), semantique=True)

    ranked: list[tuple[float, dict]] = []
    for rows, to_hit in _interroger(sources, query_embedding):
        for i, r in enumerate(rows):
            hit = to_hit(r)
            if hit is not None:
                ranked.append((1.0 / (_RRF_K + i + 1), hit))

    # ── fusion RRF : dédup par (kind, ref) en SOMMANT les rangs réciproques ──
    # Une page trouvée par lexical ET sémantique cumule ses deux contributions →
    # remonte (le vrai gain du RRF). On garde le passage lexical s'il existe.
    fused: dict[tuple, tuple[float, dict]] = {}
    for score, hit in ranked:
        key = (hit["kind"], str(hit["ref"]))
        if key in fused:
            prev_s, prev_h = fused[key]
            merged = prev_h if prev_h.get("passage") else hit
            if not merged.get("passage") and hit.get("passage"):
                merged = hit
            fused[key] = (prev_s + score, merged)
        else:
            fused[key] = (score, hit)
    instant = now or datetime.now(timezone.utc)
    ordered = sorted(((s * facteur_fraicheur(h, instant), h) for s, h in fused.values()),
                     key=lambda t: t[0], reverse=True)
    hits = [h for _, h in ordered[:limit]]
    for h in hits:
        # `verified_at` ne voyage que s'il vaut pour le texte actuel.
        if "verified_at" in h and not verifiee(h):
            del h["verified_at"]
    projects = db.project_labels(sorted({h["project_id"] for h in hits if h.get("project_id")}))
    for h in hits:
        if h.get("project_id") in projects:
            h["project_name"] = projects[h["project_id"]]["name"]
    _stamp_origins(hits, sub, org_id, projects, namespaces, apps_catalog or [])

    # Télémétrie (lot 3 Ship 1 §5) : le calllog ne trace que le MCP — log applicatif
    # anonymisé (hash de q, jamais la saisie) pour rendre les conditions V2 décidables.
    logger.info("search q_hash=%s scope=%s kinds=%s n=%d",
                hashlib.sha256(q.encode()).hexdigest()[:12], scope,
                ",".join(sorted(wanted)) if kinds else "*", len(hits))

    # `matched_by` racine DÉRIVÉ des hits (était codé « lexical » en dur → mentait
    # quand tout venait du sémantique, oto-backend#6). semantic si tous les hits le
    # sont, mixed si les deux familles cohabitent, lexical sinon.
    tones = {h.get("matched_by") for h in hits}
    root_matched = ("semantic" if tones == {"semantic"}
                    else "mixed" if "semantic" in tones and len(tones) > 1
                    else "lexical")
    out: dict = {"hits": hits, "count": len(hits), "matched_by": root_matched}
    # oto#42, entrée 2 du lot 1 : `len(ordered)` est connu ICI, trois lignes après la
    # coupe, et ne sortait pas. `count` dit honnêtement ce que la réponse contient —
    # mais rien ne disait qu'il y avait plus, et une recherche qui rend 20 sur 300 se
    # lit « voilà tout ce qui existe ». Une absence ne se rappelle jamais : l'agent
    # cherche, ne trouve pas ce qu'il voulait, et conclut que ça n'existe pas.
    # Ne se dit QUE sur troncature réelle — pas d'écart, pas de bruit.
    if len(ordered) > len(hits):
        out["total"] = len(ordered)
        out["truncated"] = True
        out["hint_truncated"] = (
            f"{len(ordered)} résultats trouvés, {len(hits)} rendus (les mieux classés). "
            "Relance avec `limit` plus haut, ou resserre la requête — ce qui manque "
            "n'est pas absent, il est plus bas dans le classement.")
    if not hits:
        out["hint"] = ("Aucun résultat — reformule (la V1 est lexicale : essaie les "
                       "mots exacts du contenu), ou navigue : `oto_project op=list` "
                       "puis l'épine du projet.")
    out.update(_sources_non_parcourues(wanted, pids))
    return out


def _instant(v) -> Optional[datetime]:
    """Un horodatage de hit (datetime, date ou ISO) en datetime UTC ; None sinon."""
    if v is None or v == "":
        return None
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
    return None


def verifiee(hit: dict) -> bool:
    """La page a-t-elle été relue (`verified_at`) depuis sa dernière écriture ?"""
    v, u = _instant(hit.get("verified_at")), _instant(hit.get("updated_at"))
    return v is not None and (u is None or v >= u)


def facteur_fraicheur(hit: dict, now: datetime) -> float:
    """Le multiplicateur de fraîcheur d'un hit : `0.5 ** (âge / demi-vie)` borné par
    `FRAICHEUR_PLANCHER`, × `BONUS_VERIFIEE` si `verifiee`. Sans `updated_at` : 1."""
    u = _instant(hit.get("updated_at"))
    f = 1.0
    if u is not None and hit.get("kind") not in FRAICHEUR_EXEMPTES:
        age_j = max(0.0, (now - u).total_seconds() / 86400.0)
        f = max(FRAICHEUR_PLANCHER, 0.5 ** (age_j / FRAICHEUR_DEMI_VIE_JOURS))
    return f * BONUS_VERIFIEE if verifiee(hit) else f


def _jour(v) -> Optional[str]:
    i = _instant(v)
    return i.date().isoformat() if i else None


# La marque d'une page relue depuis sa dernière écriture, accolée à sa date (face agent).
MARQUE_VERIFIEE = " ✓"


def compacter_pour_agent(out: dict) -> dict:
    """La réponse telle qu'un AGENT la lit (toute face sauf REST) : `updated_at` au JOUR
    (`2026-11-03`, pas `2026-11-03 14:07:12`), suivi de `MARQUE_VERIFIEE` quand la page
    est relue depuis sa dernière écriture — jamais de clé `verified_at`. Chaque hit est
    donc PLUS COURT qu'avant ce lot, quelle que soit la part de pages relues. La face
    REST (le dashboard) garde l'horodatage complet et `verified_at`."""
    for h in out.get("hits") or []:
        relue = verifiee(h)
        h.pop("verified_at", None)
        if h.get("updated_at") is not None:
            h["updated_at"] = (_jour(h["updated_at"]) or "") + (MARQUE_VERIFIEE if relue else "")
    return out


def _passage(r: dict, matched_by: str) -> Optional[str]:
    """Le fragment surligné (lexical), ou le début du texte (sémantique)."""
    if matched_by == "lexical":
        return r["headline"] if _headline_ok(r.get("headline")) else None
    return _snippet(r.get("body_excerpt") or "") or None


def _hit_source(r: dict, matched_by: str = "lexical") -> dict:
    """Un hit `source` : une page dont le genre est `source`, même forme qu'une page —
    `ref` est l'id qu'`oto_doc op=get` ouvre."""
    return {"kind": "source", "ref": r["id"], "title": r["title"],
            "project_id": r["project_id"], "description": r.get("description") or None,
            "passage": _passage(r, matched_by),
            "updated_at": r.get("updated_at"), "verified_at": r.get("verified_at"),
            "matched_by": matched_by}


def _hit_note(r: dict, matched_by: str) -> dict:
    """Ma note personnelle : un guide du palier `user` (livraison `init`), que
    `oto_guide op=read` ouvre par `{scope, slug, delivery}`."""
    return {"kind": "guide", "ref": {"scope": "user", "slug": r["slug"], "delivery": "init"},
            "title": "Note personnelle", "passage": _passage(r, matched_by),
            "updated_at": r.get("updated_at"), "matched_by": matched_by}


def _hit_profil(r: dict, matched_by: str) -> dict:
    """Ma fiche profil (`oto_profile op=get`) — `ref` toujours `me`."""
    return {"kind": "profil", "ref": "me", "title": "Fiche profil",
            "passage": _passage(r, matched_by),
            "updated_at": r.get("updated_at"), "matched_by": matched_by}


def _sources_non_parcourues(wanted: set, pids: list[int]) -> dict:
    """Le signal d'une recherche de pages qui n'a PAS parcouru les sources brutes du
    périmètre : `sources_skipped` et la phrase qui dit comment les inclure. Rien quand
    les sources étaient demandées, quand les pages ne l'étaient pas, ou quand le
    périmètre n'en porte aucune. Une sonde de présence, jamais un compte."""
    if "source" in wanted or "page" not in wanted or not db.sources_presentes(pids):
        return {}
    return {"sources_skipped": True,
            "hint_sources": (
                "Les sources brutes (transcriptions, imports) de ce périmètre n'ont pas "
                "été parcourues : elles ne le sont que sur demande. Pour les inclure, "
                "relance avec `kinds=['source']`, ou `kinds=['page','source']` avec les "
                "pages de travail.")}


def _accessible_namespaces(sub: str, org_id: int) -> list[dict]:
    """Namespaces datastore du CONTEXTE — la liste des tableaux de l'org
    (`DatastorePg.list_datastores`), en parité EXACTE : possédés par
    `ownership.proprietaires_collectifs_de_liste` (l'org, mes équipes) ∪ mes tableaux
    perso créés dans cette org (`ownership.mes_tableaux_ici`, 29/09/2026 ; dans mon org
    perso, ceux sans org de création — 07/10/2026)
    ∪ accordés à l'org et à mes équipes ∪, dans mon org perso, partagés à moi en
    personne (décision du 28/09/2026). `test_parite_recherche_liste` tient la
    parité au lieu de la répéter. Source unique du scoping des sources `tableau` ET
    `ligne` → l'invariant « cherchable ⇔ lisible » tient au grain ligne par héritage
    du ns.

    ⚠️ Les équipes sont celles du jeu de principals (mes équipes), pas l'escalade
    d'org_admin de `_active_scope` : c'est l'écart que la parité de liste tolère
    aujourd'hui pour un org_admin, inchangé par ce lot."""
    principals = ownership.principaux_de_liste(sub, org_id)
    gids = [int(p[1]) for p in principals if p[0] == "group"]
    rows = db.list_datastores_for_owners(
        ownership.proprietaires_collectifs_de_liste(sub, org_id))
    seen = {r["id"] for r in rows}
    for r in ownership.mes_tableaux_ici(ownership.mes_objets_ici(sub, org_id)):
        if r["id"] not in seen:
            rows.append(r)
            seen.add(r["id"])
    # Les orgs du jeu de principals, pas `org_id` nu : un bénéficiaire HORS de l'org
    # (projet partagé) n'en reçoit pas les partages (`ownership.owner_de_portee`).
    oids = [int(p[1]) for p in principals if p[0] == "org"]
    recus = db.list_datastores_granted_to(sub, oids, gids)
    # Partagés à moi en personne : même règle que la liste (06/11/2026).
    recus += ownership.partages_a_moi_ici(sub, org_id, db.list_datastores_shared_to_user(sub))
    for r in recus:
        if r["id"] not in seen:
            rows.append(r)
            seen.add(r["id"])
    # Vue bornée (oto#270) : même règle que la liste des tableaux.
    return ownership.borner_a_la_vue(sub, ownership.TYPE_RESSOURCE_DATASTORE, rows,
                                     rid=lambda r: r["id"])


def _stamp_origins(hits: list[dict], sub: str, org_id: int,
                   projects: dict[int, dict], namespaces: list[dict],
                   apps: Optional[list[dict]] = None) -> None:
    """Pose sur CHAQUE hit l'org où vit l'objet (`origin_org_id`) et s'il vit dans une
    AUTRE org que l'org active (`other_org`, `None` = on ne sait pas) — ADR 0071 : l'org
    d'un objet, jamais le chemin par lequel on l'atteint (`org_origin`).

    Le champ n'est jamais omis. Par grain :
    - page / brief / fichier → le PROJET (une page partagée seule, #1084, vit dans
      celui de son projet — la recherche ne la rend d'ailleurs pas, elle reste gardée
      par le projet) ;
    - tableau / ligne → le propriétaire du namespace ; personnel → inconnue (§3) ;
    - procédure → l'org active (la source ne lit que les procédures qu'elle possède) ;
    - guide → son palier : org active, plateforme (aucune org), note personnelle
      (inconnue — un nœud personnel ne porte pas son org) ;
    - connecteur → une entrée du catalogue, pas un contenu rangé dans une org ;
    - app → son propriétaire (org, équipe, ou personne et son org de création).

    Coût : aucune requête au-delà de `project_labels` (déjà lue pour les noms), sauf
    UNE, groupée, si un propriétaire est une équipe."""
    ns_by_id = {r["id"]: r for r in namespaces}
    app_by_id = {int(a["id"]): a for a in (apps or [])}
    owners = ([(p["owner_type"], p["owner_id"]) for p in projects.values()]
              + [(ns_by_id[i]["owner_type"], ns_by_id[i]["owner_id"])
                 for i in {_ns_id(h) for h in hits} if i in ns_by_id]
              + [(app_by_id[h["ref"]]["owner_type"], app_by_id[h["ref"]]["owner_id"])
                 for h in hits if h["kind"] == "app" and h["ref"] in app_by_id])
    groups = org_origin.group_orgs(owners)

    def origine(h: dict) -> org_origin.Origine:
        if h.get("project_id") is not None:
            p = projects.get(h["project_id"])
            if p is None:   # effacé entre la recherche et l'étiquette
                return None, False
            return org_origin.org_of(p["owner_type"], p["owner_id"],
                                     context_org_id=p.get("context_org_id"), groups=groups)
        if h["kind"] in ("tableau", "ligne"):
            ns = ns_by_id[_ns_id(h)]
            return org_origin.org_of(ns["owner_type"], ns["owner_id"], groups=groups)
        if h["kind"] == "procedure":
            return org_origin.org_of("org", str(org_id), groups=groups)
        if h["kind"] == "guide":
            scope = h["ref"]["scope"]
            owner_id = {"org": str(org_id), "user": sub}.get(scope, "")
            return org_origin.org_of(scope, owner_id, groups=groups)
        if h["kind"] == "connecteur":
            return None, True
        if h["kind"] == "profil":
            # Ma fiche : elle suit la personne, pas une org — inconnue, comme la note.
            return org_origin.org_of("user", sub, groups=groups)
        if h["kind"] == "app":
            a = app_by_id.get(h["ref"])
            if a is None:
                return None, False
            return org_origin.org_of(a.get("owner_type"), a.get("owner_id"),
                                     context_org_id=a.get("context_org_id"), groups=groups)
        raise ValueError(f"grain de recherche sans org d'origine : {h['kind']!r}")

    for h in hits:
        o = origine(h)
        h["origin_org_id"] = o[0]
        h["other_org"] = org_origin.other_org(o, org_id)


def _match_apps(q: str, apps: list[dict]) -> list[dict]:
    """Apps du CONTEXTE (`apps` = ce que la liste des apps de l'org rend) matchées en
    mémoire sur leur titre. Rang : titre exact > titre partiel."""
    fq = fold(q)
    scored: list[tuple[int, dict]] = []
    for a in apps:
        title = a.get("title") or ""
        ft = fold(title)
        if ft == fq:
            rank = 0
        elif fq and fq in ft:
            rank = 1
        else:
            continue
        scored.append((rank, {
            "kind": "app", "ref": int(a["id"]), "title": title,
            "updated_at": a.get("updated_at"), "matched_by": "lexical"}))
    scored.sort(key=lambda t: t[0])
    return [h for _, h in scored]


def _ns_id(hit: dict) -> Optional[int]:
    """Namespace d'un hit `tableau` (sa ref) ou `ligne` (`ref.ns_id`) ; None sinon."""
    if hit["kind"] == "tableau":
        return hit["ref"]
    if hit["kind"] == "ligne":
        return hit["ref"]["ns_id"]
    return None


def _match_tableaux(q: str, rows: list[dict]) -> list[dict]:
    """Tableaux du CONTEXTE (`rows` = `_accessible_namespaces`) matchés en mémoire sur
    nom + labels de colonnes du schéma. Rang : nom exact > nom partiel > label."""
    fq = fold(q)
    scored: list[tuple[int, dict]] = []
    for r in rows:
        name = fold(r["datastore"])
        labels = " ".join(
            fold(str(f.get("label") or f.get("key") or ""))
            for f in ((r.get("schema") or {}).get("fields") or []))
        if name == fq:
            rank = 0
        elif fq in name:
            rank = 1
        elif fq and fq in labels:
            rank = 2
        else:
            continue
        scored.append((rank, {
            "kind": "tableau", "ref": r["id"], "title": r["datastore"],
            "matched_by": "lexical"}))
    scored.sort(key=lambda t: t[0])
    return [h for _, h in scored]


def _row_hits(rows: list[dict], names: dict[int, str], matched_by: str) -> list[dict]:
    """Forme commune d'un hit `ligne` (lexical ou sémantique). Titre = nom du namespace ;
    `ref = {ns_id, row_id}` pour deep-linker la ligne ; passage = fragment JSON surligné
    (lexical), à défaut un début de la ligne."""
    out: list[dict] = []
    for r in rows:
        passage = (r["headline"] if _headline_ok(r.get("headline"))
                   else _snippet(r.get("excerpt") or "") or None)
        out.append({
            "kind": "ligne", "ref": {"ns_id": r["ns_id"], "row_id": r["row_id"]},
            "title": names.get(r["ns_id"]) or "ligne", "passage": passage,
            "updated_at": r.get("updated_at"), "matched_by": matched_by})
    return out


def _match_rows(q: str, ns: list[dict]) -> list[dict]:
    """Lignes de datastore des namespaces accessibles (`ns` = `_accessible_namespaces`),
    en LEXICAL (kind=ligne, #67 V2.1) — rend le CONTENU des tableaux trouvable (ex. « la
    ligne où figure Sylvie »), pas seulement leur nom. Même FTS que la prose (index
    d'expression), déjà classé par le SQL."""
    if not ns:
        return []
    names = {r["id"]: r["datastore"] for r in ns}
    return _row_hits(db.search_datastore_rows_fts(q, list(names.keys())), names, "lexical")


def _match_rows_semantic(ns: list[dict], query_embedding: list[float]) -> list[dict]:
    """Lignes SÉMANTIQUEMENT proches (#67 V2.2) — seuls les namespaces opt-in ont des
    embeddings (les autres sont naturellement absents). Scope IDENTIQUE au lexical
    (mêmes namespaces accessibles → invariant « cherchable ⇔ lisible »)."""
    if not ns:
        return []
    names = {r["id"]: r["datastore"] for r in ns}
    rows = db.search_datastore_rows_semantic(_pg(query_embedding), list(names.keys()))
    return _row_hits(rows, names, "semantic")


def _match_connectors(q: str, catalog: list[dict]) -> list[dict]:
    """Connecteurs du catalogue VISIBLE (injecté par la capacité — activation × RBAC
    déjà appliqués), matchés en mémoire sur name/label/description."""
    fq = fold(q)
    if not fq:
        return []
    scored: list[tuple[int, dict]] = []
    for c in catalog:
        name, label = fold(c.get("name", "")), fold(c.get("label", ""))
        blurb = fold(f"{c.get('help', '')} {c.get('description', '')}")
        if fq == name or fq == label:
            rank = 0
        elif fq in name or fq in label:
            rank = 1
        elif fq in blurb:
            rank = 2
        else:
            continue
        scored.append((rank, {
            "kind": "connecteur", "ref": c["name"], "title": c.get("label") or c["name"],
            "description": _snippet(c.get("help") or c.get("description") or "") or None,
            "matched_by": "lexical"}))
    scored.sort(key=lambda t: t[0])
    return [h for _, h in scored]
