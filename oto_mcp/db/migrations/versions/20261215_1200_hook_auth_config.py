"""La configuration NON SECRÈTE de la porte d'un webhook (docs/runner-et-automatisations.md
§Toute source : des paramètres, pas du code).

Une colonne NEUVE, nullable, sans défaut — le DDL est
`db/runner_triggers.py::DDL_COLONNE_HOOK_AUTH_CONFIG`, exécuté tel quel :
`runner_triggers.hook_auth_config JSONB` (`{params, setup_until}`). NULL = rien, l'état
de tout agent d'avant. Jamais un secret.

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` (colonne nullable sans
défaut : catalogue seul, aucune réécriture). `lock_timeout` 5 s : un échec net, qu'on
rejoue.

**Ordre avec le code : indifférent.** Le démarrage pose la colonne avant de servir
(`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde de catalogue) ; l'ancien code l'ignore
(et traite les préréglages qu'il ne connaît pas comme FERMÉS : sa garde SQL filtre par nom).

Retour arrière : retire la colonne. Les paramètres `hmac`/`static_header` et les fenêtres
d'installation se perdent : ces agents refusent alors tout jusqu'à une nouvelle pose.

Révision : 20261215_1200_hook_auth_config
Précédente : 20261212_1500_repli_plateforme
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import runner_triggers

revision = "20261215_1200_hook_auth_config"
down_revision = "20261212_1500_repli_plateforme"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(runner_triggers.DDL_COLONNE_HOOK_AUTH_CONFIG)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS "
               f"{runner_triggers.COLONNE_HOOK_AUTH_CONFIG}")
