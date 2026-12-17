---
title: Changement cassant d'une surface servie — tampon en bordure, retrait au compteur zéro
type: explanation
description: >-
  La règle qui encadre tout changement cassant d'une surface servie (outil MCP,
  route REST, argument, forme d'adresse, contrat de réponse) : le code métier
  passe tout de suite à la forme d'aujourd'hui, l'ancienne forme est traduite en
  bordure par une entrée du tampon de compatibilité (oto_mcp/deprecations.py),
  allumée par instance, tracée, et retirée quand son compteur est à zéro chez
  toutes les instances qui l'ont allumée. À charger avant de casser une surface
  servie, avant d'ajouter ou de retirer une entrée du tampon.
---

# Changement cassant d'une surface servie — tampon en bordure, retrait au compteur zéro

Décision d'Alexis du 23/11/2026. Ce dépôt n'a plus d'ADR et n'a pas de
`docs/conception/` : la décision vit ici, à côté de `alias-deprecies.md` (la table des
entrées).

## La règle

Un changement cassant d'une surface servie se fait en deux temps qui ne se mélangent
pas :

1. **Le code métier est propre tout de suite.** Il ne connaît que la forme
   d'aujourd'hui. Pas de repli, pas de double chemin, pas de « legacy » dans le
   métier : un nom de tableau y est refusé, un ancien nom d'outil y est inconnu.
2. **L'ancienne forme est traduite en bordure**, par une entrée du **tampon de
   compatibilité** — `oto_mcp/deprecations.py`, le seul module qui la connaisse. La
   traduction s'applique au bord (middleware MCP, adaptateur REST, authentification),
   avant que le métier ne lise quoi que ce soit.

Chaque entrée du tampon porte quatre choses, sans exception :

| | |
| --- | --- |
| **Un réglage d'instance, éteint par défaut** | `OTO_MCP_COMPAT_<ENTRÉE>`, déclaré dans `env_inventory.py`. Éteint, le refus du métier est servi tel quel. Allumé, l'ancienne forme est traduite. Une valeur illisible refuse le démarrage (une vérification appelée par `server.main`). |
| **Une trace par appel** | Une clé dans les `args` de la ligne du journal `tool_calls`, jamais la valeur reçue. Elle se pose sur la face MCP (relevé de l'appel) comme sur la face REST (ligne de route), sur un appel traduit comme sur un appel refusé. |
| **Un critère de retrait** | Le compteur à **zéro** chez **toutes** les instances qui ont allumé le réglage (règle du 25/09/2026, #966). Mesuré, jamais supposé. |
| **Une date de REVUE** | Une constante du module, et une issue `[AAAA-MM-JJ]` (label `échéance`). C'est le jour où l'on va lire le compteur. Elle ne change **rien** au comportement servi : ce n'est jamais une date couperet. |

Les textes servis (descriptions, guides, OpenAPI) ne documentent que la forme
d'aujourd'hui. Une réponse servie par l'ancienne forme peut le dire (« accepted,
deprecated: pass … »), jamais la recommander.

## Pourquoi

- **Le code reste propre.** Le métier ne porte ni l'ancienne forme ni sa résolution.
  Retirer l'entrée revient à supprimer quelques lignes du tampon, sans toucher au
  métier.
- **Les consommateurs ne cassent pas.** Ils vivent hors de ce dépôt : instances
  tierces, intégrations à jeton, apps, déclencheurs, procédures écrites avant le
  changement. Un retrait sec ne casse rien en CI. Il casse en production, chez
  quelqu'un d'autre. Le retrait du nom de tableau (#1786) bloquait ainsi la montée de
  version d'une instance dont des appels désignaient encore des tableaux par leur nom.
- **L'usage est mesuré.** La trace dit qui se sert encore de l'ancienne forme, par
  instance, org, compte, jeton et outil. Le retrait se décide sur un compteur, pas sur
  une date ni sur une impression.
- **Par instance.** Une instance qui n'a plus de consommateur de l'ancienne forme
  garde le refus (réglage éteint). Seule celle qui en a besoin l'allume, et elle sait
  qu'elle l'a fait.

## Ajouter une entrée

1. Le métier passe à la forme d'aujourd'hui, avec son refus nommé.
2. Dans `deprecations.py`, une section :
   - le réglage (`ENV_COMPAT_…`, lu par `interrupteurs.oui_non`, avec le nom littéral
     dans `os.environ.get("…")` pour que l'inventaire le voie) et sa vérification au
     démarrage, appelée par `server.main` ;
   - la date de revue (`REVUE_COMPAT_…`) ;
   - la traduction, une seule fonction, appelée par les bords qu'elle touche : un
     middleware MCP (`server._build_mcp`, sous le journal des appels),
     `tools/meta.executer_cible` (appel relayé), `capabilities/_rest_adapter`, et
     `api/base._authenticate` si la forme touche au chemin. Aucun bord n'existe
     aujourd'hui : le dernier tampon (tableau désigné par son nom) est retiré, et
     l'historique git de son retrait (#1296) en garde la forme ;
   - la trace : une clé de `args` (ajoutée à `server._TRACED_ARGS` si elle passe par
     le relevé MCP), et la requête qui la compte.
3. La variable dans `env_inventory.py` (classe `REGLAGE`, défaut `"0"`), puis
   `scripts/generer_env_example.py`.
4. Une ligne dans `docs/alias-deprecies.md`, et une issue `[date de revue] …` sous
   l'issue de fond.
5. Les tests : éteint, rien ne change ; allumé, traduction et trace sur chaque face ;
   l'ancienne forme qui ne désigne rien reste refusée comme avant ; la date de revue
   passée ne change rien ; le métier refuse toujours l'ancienne forme.

## Décider du retrait

À la date de revue, l'exploitation de chaque instance qui a allumé le réglage joue la
requête de l'entrée sur sa base (lecture seule, `statement_timeout`).

- **Zéro partout** : on retire l'entrée (section du tampon, bords qui n'ont plus rien
  à traduire, variable d'inventaire, ligne de la table) et on éteint le réglage dans
  la déclaration des instances.
- **Pas zéro** : on nomme les appelants (org, compte, jeton, outil), on les fait
  migrer, et on reporte la date de revue. On ne coupe pas.

## Les entrées

### Tableau désigné par son NOM — RETIRÉ le 15/12/2026 (#1296)

Le tampon (#1932) traduisait au bord un nom de tableau en numéro sur les instances qui
l'allumaient. À la revue du 14/12/2026, le compteur (`args.ref_kind = 'name'`) ne
montrait sur 14 jours qu'un appel, refusé, et aucun appel traduit : l'entrée est
retirée, avec son réglage d'instance, ses bords (middleware MCP, `oto_call`, adaptateur
REST, jeton porté) et sa traduction. Un nom est refusé partout (`400
datastore_by_name`, `datastore.errors.refus_tableau_par_nom`), avec le geste qui aboutit
: passer le numéro (`ns_id`) que rend `data_list_datastores`, ou `slot:<nom>`. La trace
`ref_kind` reste : elle compte ces refus (`docs/datastore.md`).

### Renommages de vocabulaire : anciens noms d'outils, chemins REST, valeurs

Les renommages tenus par `deprecations.py` hors réglage d'instance — les anciens noms
d'outils (`TOOLS`, dont `http*` → `api*`), les anciens chemins REST montés en 308
(`alias_rest_derives`), les valeurs réécrites (`VALEURS`, vide depuis le retrait du
lot D) — suivent la même règle (décision du
23/11/2026) :

- **Aucune date de retrait servie.** Chaque avis dit « déprécié, utilise X ; l'ancien
  nom sera retiré avec un préavis » (`PREAVIS_DE_RETRAIT`). Les 308 portent
  `Deprecation: true`, sans `Sunset`, ni en en-tête ni dans `/openapi.json`.
- **Trace** : `args.deprecated_name` (ancien nom d'outil ; pour une 308, l'ancien
  chemin gabarit, sur une ligne `kind='rest'` dont `tool` est le chemin d'aujourd'hui)
  et `args.deprecated_value = "<champ>=<valeur reçue>"` (valeur réécrite, faces MCP et
  REST). La valeur reçue n'est écrite que parce qu'elle appartient à la liste fermée
  des valeurs dépréciées.
- **Requête** :

  ```sql
  SET statement_timeout = '15s';
  SELECT kind AS face, tool, args->>'deprecated_name' AS ancien,
         args->>'deprecated_value' AS valeur, org_id, sub, token_id,
         count(*) AS appels, max(created_at) AS dernier
    FROM tool_calls
   WHERE (args ? 'deprecated_name' OR args ? 'deprecated_value')
     AND created_at >= now() - interval '30 days'
   GROUP BY 1, 2, 3, 4, 5, 6, 7
   ORDER BY appels DESC;
  ```
- **Dates de revue** : `REVUE` (30/11/2026), `REVUE_CONNECTEUR_API` (31/01/2027),
  `REVUE_DATASTORE` — sans effet sur ce qui est servi.
- **Retrait** : une PR séparée, ouverte quand le compteur est vide. Elle pose alors une
  date ferme, **au moins deux mois après le premier avis daté qu'elle servira** (art.
  8.2 du contrat de service, `PREAVIS_MOIS`). Exception : le lot D du renommage
  « guide » (ancien outil, six chemins REST, clés de réponse doublées, valeur
  `resource_type` d'hier) est retiré le 23/11/2026 sans nouvelle date, les mesures étant
  à zéro sur toutes les instances — l'avis déjà servi valait préavis (décision du
  23/11/2026).

### Rattachement Unipile d'un compte neuf sans preuve (`proof_required`) — aucun réglage

- **Changement** : #1948. La réconciliation Unipile (`POST /api/me/unipile/reconcile`,
  `GET /api/me/unipile`, `linkedin_unipile_account(op="status")`) ne rattache plus un
  candidat unique sans preuve. Un compte neuf ne se lie que sur l'`account_id` de la page
  de retour, ou sur une ligne morte du compte qui le réclame (reconnexion). Sinon,
  `bound: false`, `reason: proof_required`, rien n'est écrit et la demande reste. La forme
  de la réponse ne change pas : seule une valeur de `reason` s'ajoute.
- **Pas d'entrée au tampon, et il n'y en aura pas.** L'ancienne conduite *est* la faille :
  la demande en attente dit qui a **demandé** le lien, jamais qui l'a **parcouru**. Un
  lien transféré, parcouru par un tiers avec **son** compte de messagerie, rattachait ce
  compte à l'auteur du lien (même classe que celle fermée pour OAuth par #1900/#1914). Un
  réglage qui rallumerait l'ancienne conduite rouvrirait la faille sur l'instance qui
  l'allume : comme les retraits immédiats des envois (`docs/alias-deprecies.md`, retraits
  « pour la sécurité »), le refus est servi partout, sans traduction ni date de revue.
- **Ce que doit faire un consommateur** : relire l'`account_id` de l'adresse de retour
  (`?unipile=connected&account_id=…`) et le repasser à la réconciliation. Un front qui ne
  le relit pas ne lie plus aucun compte neuf : il se met à jour **avant** la mise en ligne
  de ce changement. Un agent demande l'`account_id` à la personne
  (`linkedin_unipile_account(op="status", account_id=…)`).
