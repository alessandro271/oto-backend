"""Les partages d'agents posés d'office : leur compte à blanc, leur passage en lecture.

Un seul choix de lignes (`partages_choisis`) sert les deux : ce que le compte à blanc annonce sur
une instance (`oto-mcp maintenance agents-sans-office`, lecture seule) est ce que la
révision `20261201_1720_agents_sans_office` rabat en lecture. Un partage choisi : le
partage d'un agent (`runner_trigger`) à une org entière, encore en écriture, sous l'une
des deux marques d'un partage que personne n'a posé — celle de la révision 0035 (chaque
agent d'avant le 02/10/2026) et celle de l'ancien réglage d'org `partage_par_defaut`.
Un partage reposé par une personne a perdu la marque (l'upsert réécrit `granted_by`) et
n'est jamais choisi.

Chaque partage rabattu est JOURNALISÉ dans la même instruction
(`partages_d_agents_rabattus`) : l'agent, l'org bénéficiaire, le rôle et la permission
d'avant, la marque, la date. C'est de quoi redonner l'écriture à qui la réclame, par un
partage nommé (`oto_trigger op=share`).

⚠️ Les marques sont écrites en LITTÉRAL : une révision ne doit pas changer de sens quand
le code qui posait ces marques disparaît.
"""
from __future__ import annotations

from ._conn import _connect
from ._partage_vivant import PARTAGE_VIVANT, PARTAGE_VIVANT_G

#: Les `granted_by` des partages d'agents posés d'office, sans geste d'une personne.
MARQUES_D_OFFICE = ("migration:0035_agents_partages_a_l_org", "reglage:partage_par_defaut")

def partages_choisis(colonnes: str) -> str:
    """Les partages d'agents qu'on rabat — le SEUL choix, pour le compte et la révision :
    le partage d'un agent à une org entière, en écriture, sous une marque d'office, et
    vivant (un partage échu ne donne plus rien, `PARTAGE_VIVANT` : ni compté ni rabattu)."""
    return (f"SELECT {colonnes} FROM resource_grants "
            "WHERE resource_type = 'runner_trigger' AND principal_type = 'org' "
            "AND permission = 'write' "
            f"AND granted_by IN ({', '.join(repr(m) for m in MARQUES_D_OFFICE)}) "
            f"AND {PARTAGE_VIVANT}")


def partages_restes_en_ecriture(colonnes: str) -> str:
    """Les partages d'agents à une org entière qui RESTENT en écriture : vivants, sans
    marque d'office — le préréglage personnel (posé au nom du propriétaire, indiscernable
    d'un partage qu'il a nommé) et les partages reposés par un admin. La révision n'y
    touche pas ; le compte à blanc les chiffre. `g` = le partage, `t` = l'agent."""
    return (f"SELECT {colonnes} FROM resource_grants g "
            "JOIN runner_triggers t ON t.id::text = g.resource_id "
            "WHERE g.resource_type = 'runner_trigger' AND g.principal_type = 'org' "
            "AND g.permission = 'write' "
            f"AND COALESCE(g.granted_by, '') NOT IN "
            f"({', '.join(repr(m) for m in MARQUES_D_OFFICE)}) "
            f"AND {PARTAGE_VIVANT_G}")


#: Les réglages d'org qui portent une clé d'agent retirée.
REGLAGES_A_NETTOYER = ("jsonb_typeof(default_sharing) = 'object' "
                       "AND jsonb_exists_any(default_sharing, ARRAY['agent', 'preset_agent'])")

_PAR_LE_PROPRIETAIRE = "COALESCE(g.granted_by = t.sub, false) AS proprio"

#: Lecture seule, rejouable avant comme après la révision (après : `agents`, `orgs`,
#: `pretes` et `reglages` à 0) :
#: - `agents`, `orgs` : les agents dont le partage d'org passerait en lecture, leurs orgs ;
#: - `pretes` : parmi ces agents, ceux dont le forfait de leur propriétaire est prêté ;
#: - `reglages` : les réglages d'org qui portent encore une clé d'agent ;
#: - `restes_proprietaire`, `restes_autres` : les partages d'agents à l'org qui RESTENT
#:   en écriture, posés au nom du propriétaire (préréglage ou partage nommé) ou d'un autre
#:   (un admin qui l'a reposé).
COMPTER = (
    "SELECT (SELECT count(DISTINCT resource_id) FROM ("
    f"{partages_choisis('resource_id')}) p) AS agents, "
    "       (SELECT count(DISTINCT principal_id) FROM ("
    f"{partages_choisis('principal_id')}) p) AS orgs, "
    "       (SELECT count(DISTINCT p.resource_id) FROM ("
    f"{partages_choisis('resource_id')}) p "
    "        JOIN runner_triggers t ON t.id::text = p.resource_id "
    "        WHERE t.forfait_prete_model IS NOT NULL) AS pretes, "
    f"       (SELECT count(*) FROM orgs WHERE {REGLAGES_A_NETTOYER}) AS reglages, "
    "       (SELECT count(*) FILTER (WHERE proprio) FROM ("
    f"{partages_restes_en_ecriture(_PAR_LE_PROPRIETAIRE)}) r) AS restes_proprietaire, "
    "       (SELECT count(*) FILTER (WHERE NOT proprio) FROM ("
    f"{partages_restes_en_ecriture(_PAR_LE_PROPRIETAIRE)}) r) AS restes_autres")

#: Ce que le compte imprime, dans cet ordre.
CLES_DU_COMPTE = ("agents", "orgs", "pretes", "reglages", "restes_proprietaire",
                  "restes_autres")

#: La révision : rabat en lecture et journalise ce qui était, en une instruction.
RABATTRE_ET_JOURNALISER = (
    "WITH avant AS ("
    + partages_choisis("resource_type, resource_id, principal_type, principal_id, role, "
                       "permission, granted_by") + " FOR UPDATE"
    "), rabattus AS ("
    "  UPDATE resource_grants g SET role = 'viewer', permission = 'read' FROM avant a "
    "  WHERE g.resource_type = a.resource_type AND g.resource_id = a.resource_id "
    "    AND g.principal_type = a.principal_type AND g.principal_id = a.principal_id "
    "  RETURNING a.resource_id, a.principal_id, a.role, a.permission, a.granted_by"
    ") "
    "INSERT INTO partages_d_agents_rabattus "
    "  (agent_id, org_id, role_avant, permission_avant, marque) "
    "SELECT resource_id, principal_id::bigint, role, permission, granted_by FROM rabattus")

#: La révision : la clé `agent` et la porte `preset_agent` sortent du réglage d'org ; un
#: réglage vidé devient NULL (le défaut).
RETIRER_LES_CLES_D_AGENT = (
    "UPDATE orgs SET default_sharing = "
    "  NULLIF(default_sharing - 'agent' - 'preset_agent', '{}'::jsonb) "
    f"WHERE {REGLAGES_A_NETTOYER}")


def compter_a_blanc() -> dict[str, int]:
    """`{agents, orgs, pretes, …}` (`COMPTER`), dans une transaction `READ ONLY` bornée à
    15 s : rien ne s'écrit, une lecture qui traîne s'arrête. Des nombres, jamais un
    identifiant ni un contenu."""
    with _connect() as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '15s'")
            r = conn.execute(COMPTER).fetchone()
    return {k: int(r[k]) for k in CLES_DU_COMPTE}
