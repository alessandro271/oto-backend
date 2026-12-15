"""L'index sémantique s'élargit : procédures, fichiers, note et profil.

Des drapeaux d'indexation sur trois tables déjà posées (`org_instructions`,
`user_account_profile`, `project_file_texts`) et une table neuve, `profile_embeddings`
— le fragment `db/schema/embeddings.py::INDEX_ELARGI`, exécuté tel quel (`ADD COLUMN IF
NOT EXISTS`, `CREATE TABLE IF NOT EXISTS`) : le démarrage pose les mêmes objets.

**Verrous.** `AccessExclusiveLock` bref sur chacune des trois tables : colonnes à défaut
CONSTANT, rangé au catalogue (PG ≥ 11), aucune réécriture. `lock_timeout` 5 s : un
échec propre se rejoue.

**Ordre avec le code : indifférent.** L'ancien code ignore les colonnes ; le nouveau
démarre en posant le fragment avant de servir.

**Dépense.** Aucun rattrapage de l'existant : les trois drapeaux naissent à FALSE
(`DEFAULT FALSE`). Seule une écriture les lève — nouvelle version d'une procédure,
fiche profil créée ou modifiée, extraction réussie d'un fichier — et le worker draine
sous son plafond du jour, premier morceau seul. La note personnelle suit la même règle
(drapeau de `props`, levé par `set_init_guide_db`, hors du rattrapage de démarrage).

Retour arrière : retire les colonnes et la table (les vecteurs de procédures et de
fichiers restent dans `aux_embeddings`, inertes : plus aucune requête ne les lit).

Révision : 20261212_1200_index_elargi
Précédente : 20261210_1910_lect_sans_truncate
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.embeddings import INDEX_ELARGI

revision = "20261212_1200_index_elargi"
down_revision = "20261210_1910_lect_sans_truncate"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(INDEX_ELARGI)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("DROP TABLE IF EXISTS profile_embeddings")
    for table in ("org_instructions", "user_account_profile", "project_file_texts"):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS embed_dirty")
