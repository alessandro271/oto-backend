---
title: Le runner, une seule boîte pour toute exécution de fond des clients
type: explanation
description: >-
  Décision du 17/12/2026 (#2269) : agents IA, recettes déclenchées, puis horloge des
  déclencheurs, tout ce qui s'exécute en fond pour les clients passe par le runner. Il
  s'installe avec chaque instance, et sa clé de machine est créée par la mise en ligne.
---

# Le runner, une seule boîte pour toute exécution de fond des clients

Issue : #2269. Origine : les déclencheurs de recette (#2018, oto-runner#55) refusent tout
déclencheur en `409 recipe_worker_unavailable` tant qu'un worker `recette` ne tourne pas,
et rien ne posait ce worker ailleurs qu'à la main.

## La décision

Tout ce qui s'exécute **en fond pour les clients** passe par **le runner**
(`otomata-tech/oto-runner`). Il s'installe avec chaque instance du tronc, et sa clé de
machine est créée par la mise en ligne, sans geste humain.

- **Une fonction du tronc n'arrive pas éteinte sur une instance.** Ce que le code sert,
  l'instance doit pouvoir l'exécuter dès sa montée.
- **Aucune clé de machine ne se crée à la main.** Un geste humain par instance et par
  rôle, c'est une instance qui diverge et un secret qui passe par une personne.

## Le partage des rôles

| Le runner porte | Le serveur garde |
| --- | --- |
| les agents IA | la réception des webhooks, qui ne fait qu'enfiler |
| les recettes déclenchées | le bac à sable et les appels d'outils : le runner reste un client pur |
| l'horloge des déclencheurs (étape 2) | ses boucles d'entretien internes (purges, archives…) |

## Les étapes

1. **Le runner est installé avec chaque instance, sa clé créée par la mise en ligne.**
   Fait pour les instances cibles (`docs/instance-cible.md`, § Le runner de l'instance) :
   - `oto-mcp runner secret` (`oto_mcp/secret_du_runner.py`) garde ou crée le secret de
     machine du worker dans la base du rôle et l'écrit dans le fichier d'environnement de
     son unité, jamais sur la sortie. Idempotent : la base ne garde que le haché, donc le
     fichier fait foi ; un fichier perdu donne un worker neuf, et les anciens du même label
     sont révoqués.
   - La montée installe le runner au commit qu'épingle le tag (`deploy/cible/runner.sha`),
     pose son unité de worker de recettes, le relance s'il a changé et attend qu'il s'arme.
   - Choix : **le tag du back-end épingle le runner** plutôt que de suivre sa branche
     principale. La compatibilité entre les deux se juge au tag, comme le reste ; le runner
     n'a pas de tags à lui.
   - Reste : notre box, dont le runner suit la branche principale d'`oto-runner` par son
     propre déploiement et dont les secrets de worker ont été posés à la main. La même
     commande lui servira quand son déploiement passera par ce chemin.
2. **L'horloge des déclencheurs passe dans le runner.** Aujourd'hui, la boucle
   `runner_tick` (`oto_mcp/boucles_de_fond.py`) enfile les travaux dus depuis le serveur.
   Elle deviendra un rôle du runner, qui demande au serveur d'enfiler, avec le même
   compare-and-swap sur `next_due` (un seul tir par échéance). Pas commencé.
3. **En option : les recettes exécutées par le runner lui-même**, plutôt que par un
   rappel `POST /api/me/recipes op=run`. Tant que le code d'une recette s'exécute dans le
   bac à sable du serveur, le rappel reste le bon chemin. Pas décidé.
