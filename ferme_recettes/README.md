# Ferme de recettes — l'agent

Le processus du bac à sable des recettes-code (Deno + Pyodide) tourne sur une box dédiée,
pas sur la box de l'API. Le serveur garde le pont, le budget et toutes les gardes des
appels d'outils (`oto_mcp/functions/pont.py`, `oto_mcp/recipes/pont.py`) ; cet agent ne
fait que lancer le processus et transporter ses lignes. **La box n'a aucun secret de
production** : ni base, ni coffre, ni clé de connecteur — seulement le secret partagé
avec le serveur qui l'appelle.

Protocole : `oto_mcp/functions/distant.py`. Côté serveur : `OTO_FUNCTIONS_FERME`
(`hôte:port`), `OTO_FUNCTIONS_FERME_SECRET` et `OTO_FUNCTIONS_FERME_TLS_CA` / `_CERT` /
`_KEY` ; non posée, le bac à sable reste local.

**Le lien est en TLS 1.3 à authentification mutuelle**, jamais en clair : une autorité
dédiée signe le certificat de l'agent (au nom ou à l'IP que le serveur déclare dans
`OTO_FUNCTIONS_FERME`) et le certificat client du serveur. Sans ses fichiers TLS,
l'agent refuse de démarrer ; le serveur aussi.

## Ce que la box porte

- une copie de `ferme_recettes/` et de `oto_mcp/functions/` (bibliothèque standard
  seulement), DU MÊME TAG que le serveur : l'empreinte (`executor.empreinte()`) doit être
  la même des deux côtés, sinon l'agent refuse : le serveur rend 429 `sandbox_busy`
  pendant 10 minutes (un déploiement en cours), puis 503 `sandbox_unavailable` ;
- le répertoire du bac à sable (`deno`, `deno_dir/`, `wheels/`) posé par
  `scripts/installer_bac_a_sable.py`, en lecture seule pour l'utilisateur de l'agent ;
- l'isolement du processus : `OTO_FUNCTIONS_ISOLATION=bwrap`, posé par le gabarit de
  l'unité (l'agent tourne sans privilège, `NoNewPrivileges=yes` ; `systemd` exigerait un
  service privilégié, et l'agent refuse de démarrer en `direct`). Sur une distribution
  qui restreint les espaces de noms utilisateur non privilégiés (Ubuntu ≥ 23.10,
  `kernel.apparmor_restrict_unprivileged_userns=1`), poser un profil AppArmor qui
  n'accorde `userns` qu'à `/usr/bin/bwrap`, par exemple
  `/etc/apparmor.d/bwrap` :

  ```
  abi <abi/4.0>,
  include <tunables/global>
  profile bwrap /usr/bin/bwrap flags=(unconfined) {
    userns,
    include if exists <local/bwrap>
  }
  ```

  puis `apparmor_parser -r /etc/apparmor.d/bwrap`.

## Réglages (environnement de l'unité)

| Variable | Rôle | Défaut |
| --- | --- | --- |
| `FERME_RECETTES_HOTE` | adresse PRIVÉE d'écoute (jamais toutes les interfaces) | — (exigée) |
| `FERME_RECETTES_PORT` | port | 8790 |
| `FERME_RECETTES_SECRET` | secret partagé (≥ 32 caractères), comparé en temps constant | — (exigé) |
| `FERME_RECETTES_TLS_CERT` / `_KEY` | certificat de l'agent et sa clé (PEM) | — (exigés) |
| `FERME_RECETTES_TLS_CA` | autorité des certificats clients admis (PEM) | — (exigée) |
| `FERME_RECETTES_CONNEXIONS` | connexions ouvertes à la fois, au-delà fermées | 32 |
| `FERME_RECETTES_PLACES` | processus simultanés | 2 |
| `FERME_RECETTES_ATTENTE_S` | attente d'une place avant le refus `busy` (bornée aussi par ce que le serveur annonce) | 20 |
| `FERME_RECETTES_DUREE_MAX_S` | durée maximale d'un processus (sa location de place) | 900 |
| `OTO_FUNCTIONS_SANDBOX_DIR` | répertoire du bac à sable | — |
| `OTO_FUNCTIONS_ISOLATION` | `bwrap` (posé par l'unité) ; `systemd` sous un service privilégié ; `direct` refusé | `bwrap` (unité) |

Dimensionner `FERME_RECETTES_PLACES` sur la mémoire : un processus en cours tient
environ 200 Mo mesurés (recette de calcul pur), plafonné à 1 Go par l'isolement.

Unité : `oto-ferme-recettes.service` (gabarit à côté).
