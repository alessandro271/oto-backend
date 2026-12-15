"""Le journal des lectures sensibles nomme la VOIE de chaque lecture et le COMPTE qui l'a
servie : `lectures_sensibles.voie` et `lectures_sensibles.compte`.

`voie` dit par quel chemin la personne a appelé l'outil marqué (`mcp`, `oto_call`,
`rest`) ; `compte`, la ref de la clé du coffre qui a servi l'appel : une org qui tient
deux comptes du même connecteur dit de quel compte vient une référence de patient
(`docs/lectures-sensibles.md` § Le journal).

Des colonnes NEUVES sur une table déjà posée — le DDL est le fragment
`db/schema/lectures_sensibles.py::VOIE_ET_COMPTE`, exécuté tel quel (`ADD COLUMN IF NOT
EXISTS`) : le démarrage pose les mêmes colonnes, une base où elles manquent les reçoit
sans qu'on les réécrive. Nullables, sans défaut : NULL = une ligne d'avant. Le
déclencheur d'ajout seul refuse UPDATE et DELETE, pas un `ALTER TABLE` : il reste tel quel,
et aucune ligne n'est réécrite.

**Verrous.** `AccessExclusiveLock` bref sur `lectures_sensibles` (catalogue seul :
colonnes nullables sans défaut, aucune réécriture). `lock_timeout` 5 s : un échec propre
se rejoue.

**Ordre avec le code : indifférent.** Le démarrage pose les colonnes avant de servir ;
l'ancien code les ignore.

Retour arrière : retire les colonnes (le journal ne dit plus la voie ni le compte des
lectures écrites depuis).

Révision : 20261210_1900_lect_voie_compte
Précédente : 20261210_1800_valeurs_a_remplir
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.lectures_sensibles import VOIE_ET_COMPTE

revision = "20261210_1900_lect_voie_compte"
down_revision = "20261210_1800_valeurs_a_remplir"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(VOIE_ET_COMPTE)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for col in ("voie", "compte"):
        op.execute(f"ALTER TABLE lectures_sensibles DROP COLUMN IF EXISTS {col}")
