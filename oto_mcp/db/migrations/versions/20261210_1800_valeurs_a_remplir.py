"""datastore_rows : l'index partiel des lignes encore vides de la recherche `values`.

La recherche `q_scope=values` lit le texte MATÉRIALISÉ de chaque ligne
(`valeurs_texte`/`valeurs_vec`, révision 0061, `db/valeurs_servies.py`). Une ligne
encore vide (`valeurs_texte IS NULL`) se cherche par l'ancien prédicat, sur les deux GIN
d'EXPRESSION `idx_datastore_rows_valeurs_fts`/`_trgm`, qui pèsent de l'ordre du
demi-gigaoctet par million de lignes et que chaque écriture de `data` maintient.

Leur retrait se fait en DEUX étiquettes (docs/instance-cible.md : une révision qui
retire se joue après le code qui cesse de lire). Celle-ci, la première, est ADDITIVE :
elle pose `idx_datastore_rows_valeurs_a_remplir (ns_id) WHERE valeurs_texte IS NULL`
(`valeurs_servies.INDEX_A_REMPLIR`), qui servira la branche « ligne vide » une fois les
GIN d'expression retirés. Rien n'est retiré, rien ne change dans la lecture
(`valeurs_servies.pretes` reste sur les deux GIN des colonnes). La suivante exigera cet
index avant de lire les colonnes, puis retirera les deux GIN d'expression.

**Posé CONCURRENTLY**, sous le verdict commun (`db/index_concurrent.py`), seuil de
10 000 lignes : la révision construit sur une petite base ; au-delà (la base servie),
elle lève `ConstructionManuelleRequise` et le geste est manuel
(docs/migrations-versionnees.md §5.1) :
`oto-mcp maintenance index-concurrents 20261210_1800_valeurs_a_remplir`, puis
`oto-mcp migrer upgrade head`. Rejouée après le geste, elle constate l'index valide et
ne fait rien. Un index INVALIDE lève `IndexInvalide`, jamais pris pour fait.

**Verrous.** `ShareUpdateExclusiveLock` sur `datastore_rows` seulement : ni lectures ni
écritures bloquées. `lock_timeout` 5 min.

**Ordre avec le code : indifférent.** Aucun code de cette étiquette ne le lit.

Retour arrière : `DROP INDEX CONCURRENTLY IF EXISTS`.

Révision : 20261210_1800_valeurs_a_remplir
Précédente : 20261210_1700_refus_alertes
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import index_concurrent, valeurs_servies

revision = "20261210_1800_valeurs_a_remplir"
down_revision = "20261210_1700_refus_alertes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    index_concurrent.poser_par_revision(op, valeurs_servies.INDEX_A_REMPLIR)


def downgrade() -> None:
    index_concurrent.retirer_par_revision(op, valeurs_servies.INDEX_A_REMPLIR)
