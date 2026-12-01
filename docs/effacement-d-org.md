---
title: Effacer une org — entière, commandée par le back de l'exploitant, vérifiée
type: reference
description: >-
  L'effacement définitif d'une org (RGPD art. 17) : commandé par le back de
  l'exploitant, après résiliation, par une seule route de service
  (`service.org.erasure`) ; l'org est suspendue sur-le-champ et purgée au terme d'un
  délai de grâce de 7 jours par le travail de fond `oto-mcp maintenance effacements`.
  Ce qui part (chaque table du classement de l'export, plus une décision écrite pour
  chacune de celles qu'il laisse), ce qui reste et pourquoi (pièces comptables, preuve
  d'acceptation des CGU sans IP), les comptes qui partent avec l'org (ceux dont c'était
  la seule), les gestes hors base (stockage, Unipile, Logto, archives froides du
  journal), le reçu, et le suivi par le service.
---

# Effacer une org

`oto_mcp/effacement/`, capacité `service.org.erasure` (`capabilities/org_erasure.py`).
Décisions du 12/11/2026 : **7 jours** de grâce ; un compte dont c'était la **seule** org
part avec elle ; l'effacement d'une PERSONNE seule (ADR 0062-D2) est un autre geste, à
venir. Décision du 01/12/2026 : **une seule route, un seul geste**. Le cœur ne connaît ni
plan ni paiement : le back de l'exploitant recueille la demande de son client, **résilie**
son abonnement, **puis** commande l'effacement. Il n'y a plus de parcours dans le cœur
(ni demande d'un admin, ni lien de confirmation, ni mail) ; une instance qui veut un
parcours pour ses clients le branche, chez elle, sur cette route.

⚠️ Ce geste **renverse** la règle « aucun hard-delete, les FK restent pour l'audit » —
pour ce seul chemin, et sous ses gardes. Archiver (`org.archive`), suspendre
(`docs/orgs-suspendues.md`), mettre un compte en pause (`docs/comptes-en-pause.md`)
restent des gestes qui ne détruisent rien.

## Le cycle

| état | qui | ce qui se passe |
|---|---|---|
| `scheduled` | le back de l'exploitant (`op=request`, `reason` facultatif : la référence de la demande chez lui) | les refus sont vérifiés, le périmètre est **figé**, l'org est **suspendue**, la purge est fixée à `requested_at + 7 j`. Encore annulable. |
| `cancelled` | le back de l'exploitant (`op=cancel`) | possible jusqu'au début de la purge ; la suspension posée par la commande est levée (et elle seule : une suspension d'une autre origine reste). |
| `running` | `oto-mcp maintenance effacements` | la purge a commencé, plus d'annulation : les étapes ci-dessous, chacune notée au reçu ; un échec garde l'état et rejoue au passage suivant. |
| `failed` | — | 5 échecs : un opérateur lit `last_error`. |
| `done` | — | reçu écrit ; périmètre figé (des comptes) retiré de la demande. |

Les états `requested` et `expired`, et les colonnes `token_hash`, `token_expires_at`,
`confirm_sub`, `confirm_email`, `org_name` et `confirmed_at` de `org_erasures`, sont
ceux de l'ancien parcours par lien : le schéma les garde jusqu'à la révision qui les
retirera, plus rien ne les écrit. Une demande `requested` restée en base échoit au
passage du travail (son lien ne se confirme plus) ; une demande posée avant le retrait
voit ce qu'elle portait de personnel vidé à sa clôture.

Surfaces (REST seule, identité de service `commerce`, sous `/api/service/`) :
`POST /api/service/orgs/{id}/erasure` (`op=plan|request|cancel|status`),
`GET /api/service/org-erasures`, `POST /api/service/org-erasures/{id}/commerce-erased`.
**Un geste de service** : aucun compte, fût-il super admin, ni jeton `oto_`, ni agent
n'atteint ces routes (`COMMERCE_SERVICE`). C'est au back de l'exploitant de vérifier que
la demande vient bien de son client.

## Refus (à la commande, et rejoués au début de la purge pour les comptes)

`operator_account` (un compte d'opérateur n'a que cette org), `tenant_admin_account` (un
admin de tenant n'a que cette org), `already_erased`, `erasure_pending`,
`erasure_disabled` (l'instance ne purge pas : `OTO_EFFACEMENTS` absente). **Aucune garde
d'abonnement** : un abonnement qui prélève encore est l'affaire du back de l'exploitant,
qui résilie avant de commander.

## Le périmètre (`effacement/perimetre.py`)

L'org, ses équipes, et toute ligne de l'org quel que soit le membre (`ParOrg`, `member`
`'<org>:<sub>'`). Les **partants** — les membres dont c'est la seule org — partent
entiers (`ParSub`, `user`, `ParSubSansOrg`) ; les **restants** gardent leur compte et ce
qui est à eux hors de l'org (leurs objets personnels, même créés dans l'org, restent à
eux). Le tenant n'est jamais du périmètre. Le périmètre est figé à la commande dans
`org_erasures.snapshot` : la purge efface les appartenances qui le définissent.

## Ce que devient chaque table (`effacement/disposition.py`)

Le classement de l'export (`export_perimetre/classement.py`) dit déjà quelles lignes
appartiennent à une org, et refuse une table non classée. L'effacement y ajoute UNE
décision : une table exportée est **effacée** (sauf `EXCEPTIONS`) ; une table que
l'export laisse (`exclue`, `instance`) est tranchée **une à une** dans `NON_EXPORTEES` —
une table sans décision REFUSE l'effacement (`disposition.verifier`, banc
`tests/effacement/test_purge_org.py`). ⚠️ **Ajouter une table au schéma, c'est la classer
ET, si l'export la laisse, trancher son effacement, dans le même commit.**

Ce qui reste, à dessein :

- **pièces comptables** (`org_subscriptions`, `billing_*`) : 10 ans (Code de commerce
  L123-22). Elles désignent l'org par clé étrangère, d'où la **pierre tombale** : la ligne
  `orgs` reste, renommée `org effacée`, toute colonne hors `PIERRE_TOMBALE_GARDE` remise à
  son défaut (une colonne ajoutée demain est vidée sans y penser), archivée, suspendue ;
- **preuve d'acceptation de nos CGU** (`legal_acceptance_events`) : la ligne reste sous
  le seul identifiant du compte, **sans IP ni navigateur** (prescription, 5 ans) ;
- **écritures du budget d'unités** (`credit_balances`, `credit_movements`) : sous un
  identifiant de payeur opaque ;
- **la demande elle-même** (`org_erasures`) : la preuve (RGPD art. 5 §2), qui ne garde à
  la fin que des comptes et des dates.

Un PARTAGE (`destinataire` du classement) part si sa ressource **ou** son destinataire est
de l'org — l'export exige les deux.

## La purge (`effacement/purge.py`, `effacement/travail.py`)

Hors du processus MCP : le timer quotidien de maintenance (**prod seulement** — la préprod
partage la base et ne doit jamais purger), **fermé par `OTO_EFFACEMENTS`** : absente, le
travail liste ce qu'il ferait et n'écrit rien. Dans l'ordre, chaque étape notée au reçu :

0. **périmètre revu** : un partant qui a rejoint une autre org pendant le délai de grâce
   devient restant et garde son compte (la liste ne fait que rétrécir) ; les refus sur
   les comptes (opérateur, admin de tenant) se rejouent ;
   **répétition** : la purge entière jouée puis ANNULÉE dans une seule transaction
   (journal sauté) — une clé étrangère qu'une ligne restante pose sur une ligne effacée
   lève ici, nommée, AVANT tout geste irréversible hors base ;
1. **objets** du stockage que l'org désigne (clés de fichiers, pièces jointes de l'agent
   intégré, avatar d'un partant, logo) — `media_store.supprimer_objet`, qui LÈVE ;
2. **Unipile** : un siège sur la clé plateforme que plus aucune org ne sert est rendu
   (supprimé chez Unipile — on le paierait, la session y survivrait) ; servi ailleurs, il
   est seulement délié ; sur la clé propre de l'org, il est à elle ;
3. **organisation Logto** miroir (double authentification), si l'org en a une ;
4. **comptes de connexion** des partants (`annuaire.supprimer_compte`) et leurs jetons
   `oto_` ; un compte d'un annuaire de tenant tiers n'est pas le nôtre : compté
   (`a_faire_par_le_tenant`). ⚠️ Puis **attente d'une heure** (`ATTENTE_APRES_COMPTES`) :
   un JWT déjà émis vit encore, et son premier appel recréerait la ligne `users` — la
   purge se termine donc au tir du lendemain ;
5. **base** : un restant dont l'org active était l'org effacée bascule sur sa plus
   ancienne org non archivée (le geste d'`archive_org`) ; la pierre tombale EN PREMIER
   (elle vide des colonnes qui désignent des lignes effacées, `kb_project_id`) ; puis les
   ENFANTS avant leurs parents (FK et `Via`), par lots de 5 000 (`ctid`), chaque lot sa
   transaction ; enfin le recomptage — un résidu relance une passe, un résidu après deux
   passes est un échec nommé. Une table qui se désigne ELLE-MÊME est tranchée dans
   `AUTO_REFERENCES` (refus sinon) : un partage dérivé d'un partage effacé part aussi
   (il élargirait un accès), une instance de connecteur héritée est détachée ;
6. **archives froides du journal** (`effacement/archives.py`) : chaque mois archivé depuis
   la création de l'org est relu en flux et redéposé SANS ses lignes, sous une clé neuve
   (une archive n'est jamais écrasée), recompté, repointé dans `journal_archives`, puis
   l'ancien objet retiré — sous le verrou consultatif de l'archivage ;
7. **done**.

Les objets du stockage sont ceux des colonnes de clé, des colonnes d'URL, ET de toute URL
de notre stockage citée dans le TEXTE d'une ligne effacée (une image déposée par un agent
n'a d'autre trace) ; les archives froides sont recopiées OCTET POUR OCTET pour les lignes
gardées (le CSV de PostgreSQL distingue NULL de `""`, le module `csv` non).

Pendant le délai de grâce, la suspension posée par la commande **ne se lève que par
l'annulation** (`service.org.erasure` `op=cancel`) : `op=resume` (super admin, commerce)
refuse en 409 `erasure_scheduled`.

Ce que l'effacement ne touche pas, et le dit : les **sauvegardes** de la base expirent selon
leur rétention (dépôt `infra`) ; les événements **Sentry** selon la leur ; le **bac à
sable** d'un abonnement de modèle (`user_model_subscriptions.sandbox_id`) vit hors base et
n'est pas détruit par ce geste. Un passage en échec est journalisé (Sentry) et rejoué ;
au-delà de 5, la demande passe en `failed` et attend un opérateur — aucune alerte dédiée.

## Le suivi par le service

`service.org.erasures` liste ce que le service n'a pas acquitté. Il a résilié AVANT de
commander : `scheduled` → rien à faire, encore annulable ; `running` → rien à faire, la
purge a commencé ; `done` → effacer sa part (ses tables par org, le client chez le
prestataire de paiement — les factures émises y restent), prévenir son client, puis
`service.org.erasure_ack`.
