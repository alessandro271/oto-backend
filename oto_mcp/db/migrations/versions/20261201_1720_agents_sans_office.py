"""Plus aucun partage d'agent posé d'office : ceux qui existent passent en lecture.

Règle du 01/12/2026 : partager un agent, c'est laisser d'autres agir avec les connecteurs
de son propriétaire ; seul un geste nommé le fait. Le code ne partage plus aucun agent à
sa naissance (ni le réglage d'org `partage_par_defaut`, clé `agent`, ni le préréglage
personnel `oto_trigger op=default_sharing`). Cette révision traite ce qu'ils ont laissé :

1. **Les partages d'agents posés d'office passent en lecture.** Un partage d'org
   (`resource_type = 'runner_trigger'`, `principal_type = 'org'`) en écriture, posé sous
   une marque et non par une personne : celle de la révision 0035 (sur chaque agent
   d'avant le 02/10/2026) ou celle du réglage d'org. Il devient `viewer`/`read` : les
   membres gardent la vue et perdent l'écriture ; le propriétaire et les admins de l'org
   ne perdent rien (leur droit ne passe pas par ce partage). `granted_by` est gardé : la
   marque dit d'où vient la ligne. Un partage reposé par une personne a perdu la marque
   (l'upsert réécrit `granted_by`) et ne bouge pas, comme tout partage nommé.
2. **La clé `agent` du réglage d'org, et la porte des préréglages (`preset_agent`),
   sortent de `orgs.default_sharing`** ; la clé `app` reste. Un réglage qui n'a plus
   rien devient NULL (le défaut). Sans ce retrait, le code de ce lot lirait une clé
   inconnue et lèverait `default_sharing_unreadable`. Une valeur stockée qui n'est pas un
   objet n'est pas touchée : elle lève déjà.

Ce qui ne part pas ici : `org_members.agent_preset_shared`, le préréglage personnel. Ce
lot retire tout code qui la lit ou l'écrit (démarrage compris) ; l'ancien code la lit
encore à chaque création d'agent, et une instance cible migre avant de démarrer le code
neuf. Sa suppression attend une révision d'un lot suivant, une fois ce code servi
partout (`docs/live-migrations.md`, la danse en N lots). Les partages que le préréglage
a posés à la naissance d'un agent portent le nom de son propriétaire et ne se
distinguent pas d'un partage nommé : ils restent.

**Verrous.** `RowExclusiveLock` sur `resource_grants` et `orgs`, sur les seules lignes
visées ; aucun DDL. `lock_timeout` 5 s : ces tables sont lues à chaque requête, un
échec net, qu'on rejoue, plutôt qu'une file de lectures bloquées.

**Ordre avec le code : AVANT la fusion.** Le code de ce lot lève
`default_sharing_unreadable` sur une clé `agent` ou `preset_agent` encore stockée (sur
la création d'une app et la console du réglage), et tiendrait pour éditeurs les membres
d'une org dont le partage d'office est encore en écriture. L'ancien code lit sans
broncher un réglage sans ces clés (un agent naît privé, les préréglages restent
permis) et un partage d'office en lecture.

**Retour arrière : refusé.** Le passage en lecture ne garde pas de quoi être défait sans
rouvrir l'écriture à des partages qu'une personne aurait repris, et les clés retirées
ne se distinguent plus. `downgrade` lève.

Révision : 20261201_1720_agents_sans_office
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

revision = "20261201_1720_agents_sans_office"
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"

#: Les `granted_by` des partages d'agents posés d'office, sans geste d'une personne : la
#: révision 0035 (agents d'avant le 02/10/2026) et le réglage d'org `partage_par_defaut`.
MARQUES_D_OFFICE = ("migration:0035_agents_partages_a_l_org", "reglage:partage_par_defaut")

RABATTRE_EN_LECTURE = (
    "UPDATE resource_grants SET role = 'viewer', permission = 'read' "
    "WHERE resource_type = 'runner_trigger' AND principal_type = 'org' "
    "  AND permission = 'write' "
    f"  AND granted_by IN ({', '.join(repr(m) for m in MARQUES_D_OFFICE)})")

RETIRER_LES_CLES_D_AGENT = (
    "UPDATE orgs SET default_sharing = "
    "  NULLIF(default_sharing - 'agent' - 'preset_agent', '{}'::jsonb) "
    "WHERE jsonb_typeof(default_sharing) = 'object' "
    "  AND jsonb_exists_any(default_sharing, ARRAY['agent', 'preset_agent'])")


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(RABATTRE_EN_LECTURE)
    op.execute(RETIRER_LES_CLES_D_AGENT)


def downgrade() -> None:
    raise RuntimeError(
        "20261201_1720_agents_sans_office est irréversible : rouvrir l'écriture des "
        "partages rabattus rendrait à toute une org les connecteurs de propriétaires qui "
        "ne l'ont pas voulu. Pour descendre sous elle, `alembic stamp "
        "20261129_1200_lectures_sensibles` (aucune révision antérieure ne lit ces "
        "lignes).")
