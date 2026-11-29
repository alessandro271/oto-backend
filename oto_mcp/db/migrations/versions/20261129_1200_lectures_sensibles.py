"""Le journal des lectures sensibles d'un connecteur, et sa conservation par org (#2029).

Deux tables NEUVES, nées entières : `lectures_sensibles` et
`lectures_sensibles_conservation` (`db/schema/lectures_sensibles.py::LECTURES_SENSIBLES`)
— posées aussi par le démarrage (`CREATE TABLE IF NOT EXISTS` de l'assemblage), même DDL.
Aucune FK. Le journal est en ajout seul ; la conservation est la durée fixée par l'org,
lue par la purge de maintenance (`oto-mcp maintenance lectures-sensibles`).

**Verrous.** Aucun sur une table existante.

**Ordre avec le code : indifférent.** Aucun outil n'est marqué dans ce lot : rien n'écrit
la table ; la route de service et la purge la lisent, l'ancien code l'ignore.

Retour arrière : retire les deux tables. Le journal se perd — à ne jouer qu'avant le
premier outil marqué.

Révision : 20261129_1200_lectures_sensibles
Précédente : 20261125_1700_responsables
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.lectures_sensibles import LECTURES_SENSIBLES

revision = "20261129_1200_lectures_sensibles"
down_revision = "20261125_1700_responsables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(LECTURES_SENSIBLES)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS lectures_sensibles_conservation")
    op.execute("DROP TABLE IF EXISTS lectures_sensibles")
