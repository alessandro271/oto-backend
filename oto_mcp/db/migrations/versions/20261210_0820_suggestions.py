"""Les suggestions des commentaires de procédure et de page
(docs/commentaires-de-procedure.md §Suggestions).

Quatre colonnes NEUVES, nullables, sans défaut, sur `procedure_comments` ET sur
`doc_comments` — le DDL est `db/suggestions_commentaires.py`, exécuté tel quel :
`suggestion TEXT` (le texte proposé à la place du passage), `resolution TEXT`
(`accepted` | `rejected`), `resolved_by TEXT`, `resolved_at TIMESTAMPTZ`. NULL partout =
un commentaire ordinaire : l'état de toutes les lignes d'avant, rien n'est recopié.

Plus un index partiel sur `resolved_by` par table (`resolved_by IS NOT NULL`) : la fusion
de comptes repointe la colonne d'un bloc (`_SUB_COLUMNS`), il lui faut un index. Écrit
ici en toutes lettres, comme `suggestions_commentaires.ddl_index` qu'exécute le
démarrage (un test les compare).

**Verrous.** Un `AccessExclusiveLock` bref par table (colonnes nullables sans défaut :
catalogue seul, aucune réécriture), puis un `ShareLock` le temps de construire l'index
(tables de commentaires, petites ; la colonne neuve est vide, l'index aussi).
`lock_timeout` 5 s : un échec net, qu'on rejoue.

**Ordre avec le code : indifférent.** Le code de ce lot lit les colonnes, mais le
démarrage les pose avant de servir (`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde de
catalogue) ; l'ancien code les ignore — une suggestion lui apparaît comme le commentaire
qu'elle porte.

Retour arrière : retire les deux index et les quatre colonnes des deux tables (les suggestions deviennent
des commentaires ordinaires ; leur texte proposé et leur issue se perdent).

Révision : 20261210_0820_suggestions
Précédente : 20261209_0948_app_edited_by
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.suggestions_commentaires import COLONNES, DDL_PAGES, DDL_PROCEDURES, TABLES

revision = "20261210_0820_suggestions"
down_revision = "20261209_0948_app_edited_by"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"
INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_procedure_comments_resolved_by ON procedure_comments (resolved_by) WHERE resolved_by IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_doc_comments_resolved_by ON doc_comments (resolved_by) WHERE resolved_by IS NOT NULL",
)


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_PROCEDURES)
    op.execute(DDL_PAGES)
    for ordre in INDEX:
        op.execute(ordre)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for nom in ("idx_procedure_comments_resolved_by", "idx_doc_comments_resolved_by"):
        op.execute(f"DROP INDEX IF EXISTS {nom}")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} "
                   + ", ".join(f"DROP COLUMN IF EXISTS {c}" for c in COLONNES))
