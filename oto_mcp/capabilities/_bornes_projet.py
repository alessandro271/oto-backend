"""Les bornes du nom et de l'icône d'un projet — deux libellés d'affichage, servis dans
les listes et la barre du haut de chaque écran de projet.

Même forme que le dossier (`_dossier.py`) : une seule définition par champ, appliquée
AVANT toute écriture par chaque geste qui reçoit la valeur de l'appelant (`create`,
`update`, `copy`), avec un refus nommé. Un projet existant hors borne reste lisible et
modifiable : seule la valeur ÉCRITE se juge, jamais celle que la ligne porte."""
from __future__ import annotations

from typing import Optional

from ..texte_tiers import hors_ligne, tient_sur_une_ligne
from ._types import AuthzDenied

# Un nom, pas un paragraphe.
NAME_MAX = 200
# Un emoji ou un nom d'icône court, pas une phrase. Compté en points de code : un emoji
# composé (séquence ZWJ, drapeau, teinte de peau) en porte plusieurs, la plus longue
# séquence courante une dizaine ; des agents en place écrivent aussi des noms d'icône
# en texte, jusqu'à 23 caractères relevés — 32 les laisse passer, pas un paragraphe.
ICON_MAX = 32


_UNE_LIGNE = ("tient sur une ligne : ni saut de ligne, ni tabulation, ni caractère de "
              "contrôle ou invisible, et rien n'a été modifié.")


def une_ligne_exigee(champ: str, valeur: Optional[str]) -> None:
    """Refus `400 name_not_single_line` si `valeur` ne tient pas sur une ligne : saut de
    ligne, tabulation, autre caractère de contrôle, séparateur Unicode, caractère de format
    invisible (`texte_tiers.hors_ligne`), nommé par son code. Un libellé se lit dans une
    liste, une barre de titre, une ligne du contexte d'un agent. Le prédicat des noms de
    projet, d'org et d'équipe ; l'icône d'un projet a le sien (`icon_not_single_line`)."""
    if valeur and (c := hors_ligne(valeur)) is not None:
        raise AuthzDenied(400, "name_not_single_line",
                          f"`{champ}` {_UNE_LIGNE} Caractère refusé : U+{ord(c):04X}.")


def nom_valide(name: Optional[str]) -> Optional[str]:
    """Le nom à écrire : `None` = champ non fourni ; sinon le nom rogné.

    Refus nommés AVANT toute écriture : `name_empty` pour un nom fait seulement de
    blancs (il effaçait le nom), `name_too_long` au-delà de `NAME_MAX` caractères après
    rognage, `name_not_single_line` pour un nom qui ne tient pas sur une ligne
    (`une_ligne_exigee`). `""` reste « non fourni » à op=update, comme il l'a toujours
    été ; à create et copy, l'absence de nom est le refus `missing_name` de l'appelant."""
    if name is None:
        return None
    nom = name.strip()
    if name and not nom:
        raise AuthzDenied(400, "name_empty",
                          "`name` ne peut pas être fait seulement d'espaces, et rien "
                          "n'a été modifié.")
    if len(nom) > NAME_MAX:
        raise AuthzDenied(400, "name_too_long",
                          f"`name` est un nom d'au plus {NAME_MAX} caractères, et rien "
                          "n'a été modifié.")
    une_ligne_exigee("name", nom)
    return nom


def icone_valide(icon: Optional[str]) -> Optional[str]:
    """L'icône à écrire, telle que reçue : `None` = champ non fourni, `""` = retirer
    l'icône (la couche db la stocke NULL).

    Refus nommés `icon_too_long` au-delà de `ICON_MAX` points de code et
    `icon_not_single_line` hors d'une ligne (`texte_tiers.tient_sur_une_ligne`), AVANT
    toute écriture."""
    if icon and not tient_sur_une_ligne(icon):
        raise AuthzDenied(400, "icon_not_single_line", f"`icon` {_UNE_LIGNE}")
    if icon is not None and len(icon) > ICON_MAX:
        raise AuthzDenied(400, "icon_too_long",
                          f"`icon` est un emoji ou un nom d'icône court, au plus {ICON_MAX} "
                          "points de code, et "
                          "rien n'a été modifié.")
    return icon
