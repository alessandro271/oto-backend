"""Apps en plusieurs fichiers : `app_blobs`, `app_trees`, et `tree_id` sur `apps`
(vivant et brouillon) et `app_revisions`.

Deux tables NEUVES et trois colonnes NEUVES, nullables, sans défaut — le DDL est le
fragment `db/schema/apps.py::ARBRES`, exécuté tel quel (`CREATE TABLE IF NOT EXISTS`,
`ADD COLUMN IF NOT EXISTS`) : le démarrage pose les mêmes, une base où elles manquent
les reçoit sans qu'on les réécrive.

**Verrous.** `AccessExclusiveLock` bref sur `apps` et `app_revisions` (catalogue seul,
aucune réécriture : colonnes nullables sans défaut). `lock_timeout` 5 s.

**Ordre avec le code : indifférent.** Le démarrage pose tables et colonnes avant de
servir ; l'ancien code les ignore — aucune app n'a d'arbre tant que le code qui en écrit
ne tourne pas, et une app sans arbre est exactement une app d'avant.

Retour arrière : retire les colonnes et les tables. Une app passée en plusieurs fichiers
garde son HTML assemblé (`apps.html`) et redevient une app d'un seul fichier ; ses
révisions en plusieurs fichiers perdent leur contenu (leur `html` est vide) — à purger
avant de redescendre si l'historique compte.

Révision : 20261217_1500_apps_arbres
Précédente : 20261216_1105_triggers_recette
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.apps import ARBRES

revision = "20261217_1500_apps_arbres"
down_revision = "20261216_1105_triggers_recette"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(ARBRES)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE apps DROP COLUMN IF EXISTS tree_id")
    op.execute("ALTER TABLE apps DROP COLUMN IF EXISTS draft_tree_id")
    op.execute("ALTER TABLE app_revisions DROP COLUMN IF EXISTS tree_id")
    op.execute("DROP TABLE IF EXISTS app_trees")
    op.execute("DROP TABLE IF EXISTS app_blobs")
