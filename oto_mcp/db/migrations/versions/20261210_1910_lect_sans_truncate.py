"""Le journal des lectures sensibles refuse aussi un `TRUNCATE`.

Le déclencheur d'ajout seul (`lectures_sensibles_ajout_seul`, `BEFORE UPDATE OR DELETE …
FOR EACH ROW`) ne voit pas un `TRUNCATE`, qui ne passe par aucun déclencheur de ligne.
Un second déclencheur, `lectures_sensibles_sans_truncate` (`BEFORE TRUNCATE … FOR EACH
STATEMENT`), appelle la même fonction, qui le refuse toujours : le drapeau de la purge
datée n'ouvre qu'un DELETE (`db/lectures_sensibles.FONCTION_AJOUT_SEUL`). Le démarrage
le pose aussi, s'il manque (`poser_ajout_seul`).

Rien dans le code ne vide la table : la purge supprime ligne à ligne, l'effacement d'une
org la conserve.

**Verrous.** `SHARE ROW EXCLUSIVE` bref sur `lectures_sensibles` (le `CREATE TRIGGER`) :
les écritures du journal attendent le temps du catalogue. `lock_timeout` 5 s : un échec
propre se rejoue.

**Ordre avec le code : indifférent.** Le démarrage du code neuf pose le même déclencheur
s'il manque ; l'ancien code ne vide jamais la table.

Retour arrière : retire le déclencheur (un `TRUNCATE` redevient possible).

Révision : 20261210_1910_lect_sans_truncate
Précédente : 20261210_1900_lect_voie_compte
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.lectures_sensibles import (DECLENCHEUR_SANS_TRUNCATE_SI_ABSENT,
                                           FONCTION_AJOUT_SEUL,
                                           NOM_DECLENCHEUR_SANS_TRUNCATE)

revision = "20261210_1910_lect_sans_truncate"
down_revision = "20261210_1900_lect_voie_compte"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(FONCTION_AJOUT_SEUL)
    op.execute(DECLENCHEUR_SANS_TRUNCATE_SI_ABSENT)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"DROP TRIGGER IF EXISTS {NOM_DECLENCHEUR_SANS_TRUNCATE} ON lectures_sensibles")
