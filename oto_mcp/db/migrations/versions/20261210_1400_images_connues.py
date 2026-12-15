"""Le registre des images CONNUES d'une app (`images_connues`) et les orgs qui les ont
apprises (`images_connues_orgs`).

Deux tables NEUVES, nées entières : `db/schema/apps.py::IMAGES_CONNUES` — posées aussi
par le démarrage (`CREATE TABLE IF NOT EXISTS` de l'assemblage), même DDL. Le
rattachement porte deux clés étrangères (`images_connues`, `orgs`, en cascade). Écrites
par les écritures d'app et de ligne qui apprennent une adresse d'image (lot allumé par
`OTO_IMAGES_CONNUES_ENABLED=1`), lues et conclues par la boucle `images_connues`
(`images_connues_worker.py`).

**Verrous.** Aucun sur une table existante (la clé étrangère vers `orgs` prend un
`SHARE ROW EXCLUSIVE` bref sur `orgs`, sans réécriture).

**Ordre avec le code : indifférent.** Le code de ce lot écrit les tables sous un point
de sauvegarde (un échec y est journalisé, jamais propagé) ; l'ancien code les ignore.

Retour arrière : retire les deux tables. Les copies déjà déposées restent dans le
stockage ; les adresses apprises se perdent (une app n'affiche plus que ce qui sera
réappris).

Révision : 20261210_1400_images_connues
Précédente : 20261210_1300_reglements_travail
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.apps import IMAGES_CONNUES

revision = "20261210_1400_images_connues"
down_revision = "20261210_1300_reglements_travail"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(IMAGES_CONNUES)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS images_connues_orgs")
    op.execute("DROP TABLE IF EXISTS images_connues")
