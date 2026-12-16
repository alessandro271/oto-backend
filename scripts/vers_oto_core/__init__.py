"""Convertir un projet d'oto 1 en arbre importable par oto-core (`node.import_tree`).

Script d'exploitation, lancé depuis le commit (`python -m scripts.vers_oto_core`), jamais
servi. Il lit un projet (ses pages, ses fichiers, les tableaux et les procédures qu'il
lie) par une source authentifiée que fournit l'appelant, et écrit un ZIP au format que
lit l'import d'oto-core : un `.md` par page ou procédure, un `.csv` par tableau, la page
d'un dossier dans `<dossier>.md` à côté de lui. Un rapport dit ce qui a été converti,
transformé ou laissé, en comptes et en identifiants, sans contenu.

Une conversion vise un espace d'arrivée : la répartition des projets entre espaces est un
paramètre (`repartition`), jamais écrite dans le code.

Les responsabilités, un module chacune :
- `lecture` : les réponses de la source (instantané sur disque, ou face REST en lecture
  seule), ramenées au modèle (`modele`) ;
- `repartition` : où va chaque projet, et quel projet pose un objet que plusieurs lient ;
- `correspondance` (avec `chemins`, `liens` et `decoupage`) : le modèle rendu en entrées
  d'arbre ;
- `zip_arbre` : les entrées écrites en ZIP, et les bornes de l'import vérifiées ;
- `fichiers` : les fichiers bruts téléchargés dans un dossier local, prêt à déposer ;
- `rapport` : des comptes et des identifiants, sans contenu.
"""
