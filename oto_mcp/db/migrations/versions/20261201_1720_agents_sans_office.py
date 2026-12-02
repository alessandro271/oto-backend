"""Plus aucun partage d'agent posé d'office : ceux qui existent passent en lecture.

Règle du 01/12/2026 : partager un agent, c'est laisser d'autres agir avec les connecteurs
de son propriétaire ; seul un geste nommé le fait. Le code ne partage plus aucun agent à
sa naissance (ni le réglage d'org `partage_par_defaut`, clé `agent`, ni le préréglage
personnel `oto_trigger op=default_sharing`). Cette révision traite ce qu'ils ont laissé :

1. **Les partages d'agents posés d'office passent en lecture, et chacun est journalisé.**
   Un partage d'org (`resource_type = 'runner_trigger'`, `principal_type = 'org'`) en
   écriture, posé sous une marque et non par une personne : celle de la révision 0035
   (sur chaque agent d'avant le 02/10/2026) ou celle du réglage d'org. Il devient
   `viewer`/`read` : les membres gardent la vue et perdent l'écriture ; le propriétaire
   et les admins de l'org ne perdent rien (leur droit ne passe pas par ce partage).
   `granted_by` est gardé : la marque dit d'où vient la ligne. Un partage reposé par une
   personne a perdu la marque (l'upsert réécrit `granted_by`) et ne bouge pas, comme
   tout partage nommé ; un partage échu ne donne plus rien et n'est pas touché. Dans
   la même instruction, chaque partage rabattu s'écrit dans la
   table NEUVE `partages_d_agents_rabattus` (agent, org bénéficiaire, rôle et permission
   d'avant, marque, date ; `db/schema/grants.py`, posée aussi par le démarrage, même
   DDL) : de quoi redonner l'écriture à qui la réclame. Le choix des lignes est celui du
   compte à blanc (`db/agents_sans_office.partages_choisis`, `oto-mcp maintenance
   agents-sans-office`), à lire sur chaque instance avant de la jouer.
2. **La clé `agent` du réglage d'org, et la porte des préréglages (`preset_agent`),
   sortent de `orgs.default_sharing`** ; la clé `app` reste. Un réglage qui n'a plus
   rien devient NULL (le défaut). Le code de ce lot ignore ces clés à la lecture (l'ancien
   code a pu en reposer une entre la révision et la montée) ; les retirer garde le
   réglage propre. Une valeur stockée qui n'est pas un objet n'est pas touchée : elle
   lève déjà.

Ce qui ne part pas ici : `org_members.agent_preset_shared`, le préréglage personnel. Ce
lot retire tout code qui la lit ou l'écrit (démarrage compris) ; l'ancien code la lit
encore à chaque création d'agent, et une instance cible migre avant de démarrer le code
neuf. Sa suppression attend une révision d'un lot suivant, une fois ce code servi
partout (`docs/live-migrations.md`, la danse en N lots). Les partages que le préréglage
a posés à la naissance d'un agent portent le nom de son propriétaire et ne se
distinguent pas d'un partage nommé : ils restent.

**Verrous.** `RowExclusiveLock` sur `resource_grants` et `orgs`, sur les seules lignes
visées (`FOR UPDATE` sur les partages choisis) ; le seul DDL crée une table neuve.
`lock_timeout` 5 s : ces tables sont lues à chaque requête, un échec net, qu'on rejoue,
plutôt qu'une file de lectures bloquées.

**Ordre avec le code : AVANT la fusion.** Le code de ce lot tiendrait pour éditeurs les
membres d'une org dont le partage d'office est encore en écriture. L'ancien code lit sans
broncher un réglage sans ces clés (un agent naît privé, les préréglages restent permis),
un partage d'office en lecture, et ignore la table neuve. Ce que l'ancien code pose entre
la révision et la montée (une clé `agent`, un partage d'office) se voit au compte à blanc
rejoué après la montée (`agents=`, `reglages=` non nuls) : la révision, idempotente, se
rejoue alors (`alembic stamp 20261129_1200_lectures_sensibles` puis `upgrade`).

**Retour arrière : refusé.** Rouvrir d'un bloc l'écriture des partages rabattus rendrait
à toute une org les connecteurs de propriétaires qui ne l'ont pas voulu ; on la redonne
au cas par cas, d'après le journal. `downgrade` lève.

Révision : 20261201_1720_agents_sans_office
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.agents_sans_office import RABATTRE_ET_JOURNALISER, RETIRER_LES_CLES_D_AGENT
from oto_mcp.db.schema.grants import PARTAGES_D_AGENTS_RABATTUS

revision = "20261201_1720_agents_sans_office"
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(PARTAGES_D_AGENTS_RABATTUS)
    op.execute(RABATTRE_ET_JOURNALISER)
    op.execute(RETIRER_LES_CLES_D_AGENT)


def downgrade() -> None:
    raise RuntimeError(
        "20261201_1720_agents_sans_office est irréversible : rouvrir l'écriture des "
        "partages rabattus rendrait à toute une org les connecteurs de propriétaires qui "
        "ne l'ont pas voulu (le journal `partages_d_agents_rabattus` sert à la redonner au "
        "cas par cas). Pour descendre sous elle, `alembic stamp "
        "20261129_1200_lectures_sensibles` (aucune révision antérieure ne lit ces "
        "lignes).")
