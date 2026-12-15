"""Embeddings des sources NON-page (oto/#6 C) : briefs de projet + guides on-demand.

Miroir de `doc_embeddings` pour des sources keyées `(kind, ref)` dans `aux_embeddings`.
Le worker `embed_worker` draine `list_dirty_aux` après les docs ; la recherche ajoute
`search_briefs_semantic`/`search_guides_semantic` quand un vecteur de requête est fourni.
Scope guides IDENTIQUE au lexical (`search_guides_fts`) : platform ∪ org active ∪ user.

**Les guides sont des NŒUDS depuis le lot M1** (blueprint ADR 0054/0063) : cette
outbox lit `nodes` depuis #282, plus la table `guides` — sans quoi un guide écrit
depuis M1 n'entrait dans aucun index et sortait de `oto_search` en silence. La table
est sortie du code le 23/09/2026 (oto#239).

⚠️ **Le genre est `node`, pas `guide`, et ce n'est pas cosmétique** : `ref` est
désormais un `nodes.id`, alors que les lignes `kind='guide'` déjà en base portent un
`guides.id` — deux séquences indépendantes. Sous le même genre, les deux keyings se
recouvriraient (`UNIQUE (kind, ref)`) et la PROD, qui tourne l'ancien code sur CETTE
MÊME base, servirait l'embedding d'un AUTRE guide sans la moindre erreur. Les lignes
`kind='guide'` sont restées intactes le temps de la fenêtre ; la révision
`0051_guides_retiree` les purge avec la table.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect

# Le genre d'un embedding keyé sur `nodes.id`. Générique par construction : les pages
# et les tableaux qui rejoindront `nodes` (lots M2/M3) s'y rangeront tels quels.
NODE_KIND = "node"

# Texte indexé d'une couche de contexte, mêmes trois champs qu'au temps de `guides`
# (titre + chapô + corps) — la prose vit dans `props`.
_NODE_TEXT = ("coalesce(props->>'title','') || E'\n' || coalesce(props->>'description','') "
              "|| E'\n' || coalesce(props->>'body_md','')")

# Marqueur d'outbox d'un nœud. `nodes` ne porte PAS de colonne `embed_dirty` : la
# forme de la table est MESURÉE (banc M0, forme B) et chaque colonne se paie cent
# mille fois sur un vivier (0063-D3 garde-fou 1) → le drapeau est une propriété,
# comme la livraison. **Posé à l'écriture par `db/guides.py`** (`'embed_dirty', TRUE`
# dans les `jsonb_build_object` de la façade), lu et retiré ici.
NODE_DIRTY_SQL = "(props->>'embed_dirty') = 'true'"

# La NOTE PERSONNELLE (12/12/2026) : la couche `init` du palier `user` — la voix de la
# personne, injectée à chacune de ses sessions. C'est la SEULE couche init indexée : les
# readmes d'org, d'équipe et de plateforme sont déjà injectés à tout le monde, les
# indexer paierait des vecteurs que personne ne cherche. Cherchable par sa propriétaire
# SEULE (`search_note_fts`, `search_note_semantic`), jamais par la source `guide`.
NOTE_SQL = "(owner_type = 'user' AND props->>'delivery' = 'init')"
# Ce que le worker indexe parmi les nœuds : les guides on-demand et la note perso.
NODE_INDEXABLE_SQL = f"(props->>'delivery' = 'on-demand' OR {NOTE_SQL})"

# Backfill de l'outbox (#282), joué par `_init` : toute couche on-demand sans
# embedding SOUS LE NOUVEAU KEYING est remise à indexer. Sans lui, les lignes
# converties au lot M1 resteraient hors de la recherche sémantique, personne ne les
# rouvrant jamais. Idempotent : une fois l'embedding posé, la ligne n'est plus
# re-marquée. (Il suivait la recopie `guides`→`nodes`, retirée du démarrage le
# 23/09/2026 avec la table elle-même — oto#239 ; il n'a plus d'ordre à respecter.)
# ⚠️ Les guides on-demand SEULS, pas `NODE_INDEXABLE_SQL` : la note personnelle
# n'entre dans la file qu'à son écriture (`set_init_guide_db`), aucun rattrapage des
# notes d'avant l'index élargi.
MARK_NODES_TO_EMBED_SQL = f"""
    UPDATE nodes SET props = props || '{{"embed_dirty": true}}'::jsonb
     WHERE props->>'delivery' = 'on-demand'
       AND ({NODE_DIRTY_SQL}) IS NOT TRUE
       AND length(COALESCE(props->>'body_md', '')) > 0
       AND id NOT IN (SELECT ref FROM aux_embeddings WHERE kind = '{NODE_KIND}')
       AND NOT EXISTS (SELECT 1 FROM embed_sources s WHERE s.source = '{NODE_KIND}'
                       AND s.ref = nodes.id::text AND s.echec_raison IS NOT NULL)
"""


def list_dirty_aux(limit: int = 16, *, stable_s: int = 0) -> list[dict]:
    """Briefs + guides on-demand à (ré)indexer (`embed_dirty`), forme uniforme
    `{kind, ref, text}`. Ne prend que les sources à TEXTE non trivial (un brief vide
    n'a rien à indexer), inchangées depuis `stable_s` secondes, hors de celles qu'un
    autre processus a réservées."""
    from . import embed_file
    with _connect() as conn:
        briefs = conn.execute(
            "SELECT 'brief' AS kind, id AS ref, "
            "coalesce(name,'') || E'\n' || coalesce(brief_md,'') AS text "
            "FROM projects WHERE embed_dirty AND archived_at IS NULL "
            "AND length(coalesce(brief_md,'')) > 0 "
            f"AND {embed_file.hors_bail_sql('brief', 'projects.id')} "
            "AND updated_at <= NOW() - make_interval(secs => %s) ORDER BY id LIMIT %s",
            (stable_s, limit)).fetchall()
        guides = conn.execute(
            f"SELECT '{NODE_KIND}' AS kind, id AS ref, {_NODE_TEXT} AS text "
            f"FROM nodes WHERE {NODE_DIRTY_SQL} AND {NODE_INDEXABLE_SQL} "
            "AND length(coalesce(props->>'body_md','')) > 0 "
            f"AND {embed_file.hors_bail_sql(NODE_KIND, 'nodes.id')} "
            "AND updated_at <= NOW() - make_interval(secs => %s) ORDER BY id LIMIT %s",
            (stable_s, limit)).fetchall()
        return [dict(r) for r in list(briefs) + list(guides)]


def _clear_aux_dirty(conn, kind: str, ref: int) -> None:
    if kind == "brief":
        conn.execute("UPDATE projects SET embed_dirty = FALSE WHERE id = %s", (ref,))
        return
    if kind == PROCEDURE_KIND:
        conn.execute("UPDATE org_instructions SET embed_dirty = FALSE WHERE id = %s", (ref,))
        return
    if kind == FILE_KIND:
        conn.execute("UPDATE project_file_texts SET embed_dirty = FALSE WHERE file_id = %s",
                     (ref,))
        return
    # Nœud : le drapeau est une clé de `props`, on la retire (absente ⟹ propre).
    conn.execute("UPDATE nodes SET props = props - 'embed_dirty' WHERE id = %s", (ref,))


def upsert_aux_embedding(kind: str, ref: int, content_sha: str,
                         embedding_literal: str, model: str) -> None:
    """Pose/rafraîchit l'embedding d'un brief/guide ET baisse son dirty, en UNE
    transaction (idempotent, ne perd pas une écriture concurrente)."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO aux_embeddings (kind, ref, content_sha, embedding, model) "
            "VALUES (%s, %s, %s, %s::halfvec, %s) "
            "ON CONFLICT (kind, ref) DO UPDATE SET content_sha = EXCLUDED.content_sha, "
            "embedding = EXCLUDED.embedding, model = EXCLUDED.model, updated_at = NOW()",
            (kind, ref, content_sha, embedding_literal, model))
        _clear_aux_dirty(conn, kind, ref)


def get_aux_embedding_sha(kind: str, ref: int) -> Optional[str]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT content_sha FROM aux_embeddings WHERE kind = %s AND ref = %s",
            (kind, ref)).fetchone()
        return row["content_sha"] if row else None


def clear_aux_dirty(kind: str, ref: int) -> None:
    with _connect() as conn:
        _clear_aux_dirty(conn, kind, ref)


def search_briefs_semantic(query_literal: str, project_ids: list[int], *,
                           limit: int = 20, max_distance: float = 0.6) -> list[dict]:
    """Briefs proches du sens de la requête, scopés aux projets accessibles (mêmes
    `project_ids` que le lexical `search_project_briefs`)."""
    if not project_ids:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT p.id, p.name, p.updated_at, "
            "left(p.brief_md, 400) AS body_excerpt, e.embedding <=> %s::halfvec AS distance "
            "FROM aux_embeddings e JOIN projects p ON p.id = e.ref "
            "WHERE e.kind = 'brief' AND p.id = ANY(%s) AND (e.embedding <=> %s::halfvec) < %s "
            "ORDER BY e.embedding <=> %s::halfvec LIMIT %s",
            (query_literal, project_ids, query_literal, max_distance, query_literal, limit)
        ).fetchall()
        return [dict(r) for r in rows]


def search_guides_semantic(query_literal: str, org_id: Optional[int], sub: Optional[str],
                           *, limit: int = 20, max_distance: float = 0.6) -> list[dict]:
    """Guides on-demand proches du sens, MÊME scope que le lexical `search_guides_fts` :
    plateforme ∪ org active ∪ user (`sub=None` : aucun guide personnel). Jointure sur `nodes` (#282) : `scope` EST
    l'`owner_type`, la prose vit dans `props` — mêmes clés de retour qu'avant."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT g.owner_type AS scope, g.owner_id, g.props->>'slug' AS slug, "
            "coalesce(g.props->>'title','') AS title, "
            "coalesce(g.props->>'description','') AS description, g.updated_at, "
            "left(coalesce(g.props->>'body_md',''), 400) AS body_excerpt, "
            "e.embedding <=> %s::halfvec AS distance "
            "FROM aux_embeddings e JOIN nodes g ON g.id = e.ref "
            f"WHERE e.kind = '{NODE_KIND}' AND g.props->>'delivery' = 'on-demand' "
            "AND (g.owner_type = 'platform' OR (g.owner_type = 'org' AND g.owner_id = %s) "
            "     OR (g.owner_type = 'user' AND g.owner_id = %s)) "
            "AND (e.embedding <=> %s::halfvec) < %s "
            "ORDER BY e.embedding <=> %s::halfvec LIMIT %s",
            (query_literal, str(org_id or ""), sub, query_literal, max_distance,
             query_literal, limit)
        ).fetchall()
        return [dict(r) for r in rows]


# ── Index élargi (12/12/2026) : procédures, fichiers, note et profil ─────────────
#
# Même file (`embed_worker`), même plafond du jour, même empreinte par morceau, et le
# PREMIER morceau seulement (`multi=False`) : ≤ 6 000 octets, donc ≤ ~6 000 tokens par
# source au pire. Aucun rattrapage massif hors du worker : un drapeau levé, le worker
# draine sous son plafond.

PROCEDURE_KIND = "procedure"   # aux_embeddings.ref = org_instructions.id
FILE_KIND = "file"             # aux_embeddings.ref = project_files.id

# Le périmètre de la source `procedure`, IDENTIQUE au lexical (`search_procedures_fts`) :
# procédures de l'org, vivantes, hors relique `claude_md`. Les personnelles et
# d'équipe ne sont pas cherchées, donc pas payées.
PROCEDURE_CHERCHABLE_SQL = ("owner_type = 'org' AND slug <> 'claude_md' "
                            "AND archived_at IS NULL")
_PROCEDURE_TEXT = ("coalesce(title,'') || E'\\n' || coalesce(description,'') || E'\\n' "
                   "|| coalesce(body_md,'')")
# Fichier : son nom et sa vitrine, puis le DÉBUT du texte extrait (le premier morceau
# seul est embarqué ; lire 8 000 caractères suffit à le former sans tirer un PDF entier).
_FILE_TEXT_INDEXE = ("coalesce(f.filename,'') || E'\\n' || coalesce(f.title,'') || E'\\n' "
                     "|| coalesce(f.description,'') || E'\\n' || left(t.extracted_text, 8000)")


def list_dirty_procedures(limit: int = 16, *, stable_s: int = 0) -> list[dict]:
    """Procédures cherchables à (ré)indexer, `{kind, ref, text}`."""
    from . import embed_file
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT '{PROCEDURE_KIND}' AS kind, id AS ref, {_PROCEDURE_TEXT} AS text "
            f"FROM org_instructions WHERE embed_dirty AND {PROCEDURE_CHERCHABLE_SQL} "
            "AND length(coalesce(body_md,'')) > 0 "
            f"AND {embed_file.hors_bail_sql(PROCEDURE_KIND, 'org_instructions.id')} "
            "AND updated_at <= NOW() - make_interval(secs => %s) ORDER BY id LIMIT %s",
            (stable_s, limit)).fetchall()
        return [dict(r) for r in rows]


def list_dirty_files(limit: int = 16, *, stable_s: int = 0) -> list[dict]:
    """Fichiers au texte extrait à (ré)indexer, `{kind, ref, text}`. Le drapeau n'est
    levé qu'à l'extraction réussie (`save_extracted_text`) : aucun rattrapage des
    fichiers extraits avant ce lot."""
    from . import embed_file
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT '{FILE_KIND}' AS kind, t.file_id AS ref, {_FILE_TEXT_INDEXE} AS text "
            "FROM project_file_texts t JOIN project_files f ON f.id = t.file_id "
            "WHERE t.embed_dirty AND t.status = 'ok' "
            f"AND {embed_file.hors_bail_sql(FILE_KIND, 't.file_id')} "
            "AND t.extracted_at <= NOW() - make_interval(secs => %s) "
            "ORDER BY t.file_id LIMIT %s", (stable_s, limit)).fetchall()
        return [dict(r) for r in rows]


def search_procedures_semantic(query_literal: str, org_id: int, *, limit: int = 20,
                               max_distance: float = 0.6) -> list[dict]:
    """Procédures proches du sens, MÊME périmètre que `search_procedures_fts`."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT o.slug, o.title, o.description, o.updated_at, "
            "left(o.body_md, 400) AS body_excerpt, e.embedding <=> %s::halfvec AS distance "
            "FROM aux_embeddings e JOIN org_instructions o ON o.id = e.ref "
            f"WHERE e.kind = '{PROCEDURE_KIND}' AND o.owner_id = %s "
            # `PROCEDURE_CHERCHABLE_SQL`, aliasé (`test_index_elargi` tient l'égalité).
            "AND o.owner_type = 'org' AND o.slug <> 'claude_md' AND o.archived_at IS NULL "
            "AND (e.embedding <=> %s::halfvec) < %s "
            "ORDER BY e.embedding <=> %s::halfvec LIMIT %s",
            (query_literal, str(org_id), query_literal, max_distance, query_literal, limit)
        ).fetchall()
        return [dict(r) for r in rows]


def search_files_semantic(query_literal: str, project_ids: list[int], *, limit: int = 20,
                          max_distance: float = 0.6) -> list[dict]:
    """Fichiers proches du sens (nom, vitrine, début du texte), scopés aux projets
    accessibles — mêmes `project_ids` que `search_file_contents`."""
    if not project_ids:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT f.id, f.project_id, f.filename, f.title, f.created_at, "
            "left(t.extracted_text, 400) AS body_excerpt, "
            "e.embedding <=> %s::halfvec AS distance "
            "FROM aux_embeddings e JOIN project_files f ON f.id = e.ref "
            "JOIN project_file_texts t ON t.file_id = f.id "
            f"WHERE e.kind = '{FILE_KIND}' AND f.project_id = ANY(%s) AND t.status = 'ok' "
            "AND (e.embedding <=> %s::halfvec) < %s "
            "ORDER BY e.embedding <=> %s::halfvec LIMIT %s",
            (query_literal, project_ids, query_literal, max_distance, query_literal, limit)
        ).fetchall()
        return [dict(r) for r in rows]


# ── Note et profil : à leur propriétaire SEUL ───────────────────────────────
#
# ⚠️ Le prédicat de propriété est dans le SQL (`owner_id = sub`, `sub = sub`), jamais un
# filtre après coup : aucun autre membre, admin d'org ou admin de plateforme ne les
# trouve, quelle que soit la portée. `sub` = celui de l'appel (`ctx.sub`), le principal
# même dont `oto_profile` rend la fiche et dont le handshake injecte la note.

def search_note_fts(q: str, sub: str, *, limit: int = 1) -> list[dict]:
    """La note personnelle de `sub` si elle porte la requête (lexical)."""
    from .search import NODES_TEXT, _prose_query, rank_expr
    if not sub:
        return []
    return _prose_query(
        "nodes", NODES_TEXT,
        "id, owner_id, props->>'slug' AS slug, updated_at",
        "coalesce(props->>'body_md','')",
        f"{NOTE_SQL} AND owner_id = %s", (sub,), q, limit, rank_vec=rank_expr("nodes"))


def search_note_semantic(query_literal: str, sub: str, *,
                         max_distance: float = 0.6) -> list[dict]:
    """La note personnelle de `sub` si elle est proche du sens (aucun kNN : une ligne)."""
    if not sub:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT g.id, g.owner_id, g.props->>'slug' AS slug, g.updated_at, "
            "left(coalesce(g.props->>'body_md',''), 400) AS body_excerpt, "
            "e.embedding <=> %s::halfvec AS distance "
            f"FROM nodes g JOIN aux_embeddings e ON e.kind = '{NODE_KIND}' AND e.ref = g.id "
            # `NOTE_SQL`, aliasé.
            "WHERE g.owner_type = 'user' AND g.props->>'delivery' = 'init' "
            "AND length(coalesce(g.props->>'body_md','')) > 0 "
            "AND g.owner_id = %s AND (e.embedding <=> %s::halfvec) < %s",
            (query_literal, sub, query_literal, max_distance)).fetchall()
        return [dict(r) for r in rows]


PROFIL_SOURCE = "profil"       # embed_sources.source ; ref = sub


def list_dirty_profiles(limit: int = 16, *, stable_s: int = 0) -> list[dict]:
    """Fiches profil à (ré)indexer, `{ref: sub, text}` — fiches non vides seulement."""
    from . import embed_file
    with _connect() as conn:
        rows = conn.execute(
            "SELECT sub AS ref, profile::text AS text FROM user_account_profile "
            "WHERE embed_dirty AND profile <> '{}'::jsonb "
            f"AND {embed_file.hors_bail_sql(PROFIL_SOURCE, 'user_account_profile.sub')} "
            "AND updated_at <= NOW() - make_interval(secs => %s) ORDER BY sub LIMIT %s",
            (stable_s, limit)).fetchall()
        return [dict(r) for r in rows]


def get_profile_embedding_sha(sub: str) -> Optional[str]:
    with _connect() as conn:
        row = conn.execute("SELECT content_sha FROM profile_embeddings WHERE sub = %s",
                           (sub,)).fetchone()
        return row["content_sha"] if row else None


def upsert_profile_embedding(sub: str, content_sha: str, embedding_literal: str,
                             model: str) -> None:
    """Pose le vecteur de la fiche de `sub` ET baisse son drapeau, en une transaction."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO profile_embeddings (sub, content_sha, embedding, model) "
            "VALUES (%s, %s, %s::halfvec, %s) "
            "ON CONFLICT (sub) DO UPDATE SET content_sha = EXCLUDED.content_sha, "
            "embedding = EXCLUDED.embedding, model = EXCLUDED.model, updated_at = NOW()",
            (sub, content_sha, embedding_literal, model))
        conn.execute("UPDATE user_account_profile SET embed_dirty = FALSE WHERE sub = %s",
                     (sub,))


def clear_profile_dirty(sub: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE user_account_profile SET embed_dirty = FALSE WHERE sub = %s",
                     (sub,))


def search_profile_fts(q: str, sub: str) -> list[dict]:
    """La fiche profil de `sub` si elle porte la requête (lexical)."""
    from .search import _prose_query
    if not sub:
        return []
    return _prose_query(
        "user_account_profile", "profile::text", "sub, updated_at", "profile::text",
        "sub = %s", (sub,), q, 1)


def search_profile_semantic(query_literal: str, sub: str, *,
                            max_distance: float = 0.6) -> list[dict]:
    """La fiche profil de `sub` si elle est proche du sens (aucun kNN : une ligne)."""
    if not sub:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT p.sub, p.updated_at, left(p.profile::text, 400) AS body_excerpt, "
            "e.embedding <=> %s::halfvec AS distance "
            "FROM profile_embeddings e JOIN user_account_profile p ON p.sub = e.sub "
            "WHERE e.sub = %s AND (e.embedding <=> %s::halfvec) < %s",
            (query_literal, sub, query_literal, max_distance)).fetchall()
        return [dict(r) for r in rows]
