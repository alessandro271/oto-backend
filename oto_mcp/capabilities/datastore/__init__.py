"""Les capacités du datastore (ADR 0046) : tableaux, lignes, schéma, colonnes,
partage, file de travail, journal.

Package sans surface propre — `capabilities/__init__.py` importe chaque module pour
son effet de DÉCLARATION. `common` porte ce que ces capacités partagent (le 404 qui
dit OÙ vit un tableau, l'horodatage, la garde du propriétaire demandé), aucun
descripteur. `creation` non plus : c'est le corps de `data_create_datastore` au nom
d'un propriétaire, dans un projet, en lot — appelé par le tool, sans route propre.
"""
