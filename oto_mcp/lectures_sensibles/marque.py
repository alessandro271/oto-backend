"""La MARQUE « lecture sensible » d'un outil : sa déclaration, et le registre qui les tient.

Un outil marqué rend le contenu d'un dossier sensible (un dossier patient). Sa déclaration
dit, sans rien exécuter, comment journaliser un appel :

- `nature(args)` : ce qui est lu (`visit`, `prescription`, `consent`…), lu dans les
  ARGUMENTS ;
- `servis(args, charge)` : UNE entrée `Servi` par patient servi, lue dans la RÉPONSE
  (`charge` = le résultat de l'outil, déballé : un objet ou une liste) — une liste de N
  patients rend N entrées, une liste vide n'en rend aucune ;
- `patient_exige` : le nom de l'argument qui DÉSIGNE le patient quand la réponse ne le
  porte pas. L'appel sans cet argument est refusé AVANT l'appel au connecteur
  (`sensitive_read_patient_required`), et un `Servi` sans patient le prend de lui ;
- `args_empreintes` : les arguments qui ne passent jamais en clair au journal d'appels
  (`tool_calls`) — une recherche par nom (`search`), par exemple. Ils y partent en
  empreinte (`journal_secrets.secret_arg_names`).
- `acces` : QUI peut lire. `ACCES_ADMIN_DIRECT` (défaut) : un administrateur MEMBRE de
  l'org de l'appel, appelant directement — le contenu d'un dossier ; et rien de ce qui
  est servi n'est gardé (agent intégré, fil des runs, écriture dans un tableau).
  `ACCES_JOURNALISE` : tout appelant que l'outil sert déjà (membre, agent hébergé,
  recette, agent intégré), chaque lecture journalisée de la même façon — un outil
  ouvert dont la décision est de tracer, pas de fermer.

Les références (`patient`, `dossier`) sont OPAQUES : un identifiant de l'outil de l'org,
jamais un nom, une adresse ni un texte. Rien ici ne peut le vérifier : c'est la règle
d'écriture d'une déclaration, relue avec elle.

Le registre est VIDE sur cette instance tant qu'aucun outil n'est marqué : le mécanisme
existe, aucun outil servi ne change de comportement. Ce module reste PUR (aucun import
d'oto_mcp) : le journal d'appels, l'agent intégré et le masquage des arguments le lisent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

#: Longueur maximale d'une référence opaque : un identifiant, pas un texte.
REF_MAX = 128

#: Réservé à un administrateur membre de l'org, en appel direct ; rien n'est gardé.
ACCES_ADMIN_DIRECT = "admin_direct"
#: Ouvert à qui l'outil sert déjà ; chaque lecture journalisée.
ACCES_JOURNALISE = "journalise"
ACCES = frozenset({ACCES_ADMIN_DIRECT, ACCES_JOURNALISE})


@dataclass(frozen=True)
class Servi:
    """Un patient servi par l'appel, et le dossier lu pour lui (référence opaque, ou None
    quand l'outil sert le patient sans dossier distinct)."""
    patient: Optional[str]
    dossier: Optional[str] = None


@dataclass(frozen=True)
class LectureSensible:
    """La déclaration d'un outil marqué (voir le docstring du module)."""
    outil: str
    connecteur: str
    nature: Callable[[dict], str]
    servis: Callable[[dict, Any], Iterable[Servi]]
    patient_exige: Optional[str] = None
    args_empreintes: frozenset = field(default_factory=frozenset)
    acces: str = ACCES_ADMIN_DIRECT

    @property
    def reservee(self) -> bool:
        """Réservée (admin membre, appel direct, rien gardé) — le mode par défaut."""
        return self.acces == ACCES_ADMIN_DIRECT


_MARQUES: dict[str, LectureSensible] = {}


class DeclarationInvalide(ValueError):
    """Une déclaration refusée au moment où elle se pose (jamais à l'appel)."""


def declarer(m: LectureSensible) -> LectureSensible:
    """Pose la marque de `m.outil`. Un outil ne se déclare qu'une fois : deux
    déclarations diraient deux façons de journaliser le même appel."""
    if not m.outil or not m.connecteur:
        raise DeclarationInvalide("une lecture sensible nomme son outil et son connecteur")
    if not callable(m.nature) or not callable(m.servis):
        raise DeclarationInvalide(f"`{m.outil}` : `nature` et `servis` sont des fonctions")
    if m.acces not in ACCES:
        raise DeclarationInvalide(
            f"`{m.outil}` : `acces` vaut {' ou '.join(sorted(ACCES))}, pas {m.acces!r}")
    if m.outil in _MARQUES:
        raise DeclarationInvalide(f"`{m.outil}` est déjà marqué lecture sensible")
    _MARQUES[m.outil] = m
    return m


def retirer(outil: str) -> None:
    """Retire une marque — pour les tests, qui posent les leurs et les reprennent."""
    _MARQUES.pop(outil, None)


#: Les connecteurs dont AUCUN outil ne laisse son message d'erreur au journal d'appels
#: ni à Sentry, marqué ou non : leurs messages peuvent citer une réponse de l'amont qui
#: nomme une personne. Seul le code de l'erreur est gardé.
_CONNECTEURS_TUS: set = set()


def taire_les_erreurs(connecteur: str) -> None:
    """Déclare que les erreurs des outils de `connecteur` ne gardent que leur code."""
    if not connecteur:
        raise DeclarationInvalide("taire les erreurs de quel connecteur ?")
    _CONNECTEURS_TUS.add(connecteur)


def connecteurs_tus() -> frozenset:
    return frozenset(_CONNECTEURS_TUS)


@dataclass(frozen=True)
class SansConservation:
    """Un connecteur SERVI SANS CONSERVATION : ses outils (hors `sauf`) restent appelables
    par qui ils servent, mais leur RÉSULTAT ne survit pas à l'échange en cours — ni le fil
    d'un run, ni la conversation de l'agent intégré une fois le tour fini, ni un tableau
    (`via`, recette) ; `args_empreintes` ne passent jamais en clair au journal d'appels."""
    connecteur: str
    sauf: frozenset = field(default_factory=frozenset)
    args_empreintes: frozenset = field(default_factory=frozenset)


_SANS_CONSERVATION: dict[str, SansConservation] = {}


def servir_sans_conserver(connecteur: str, sauf: Iterable[str] = (),
                          args_empreintes: Iterable[str] = ()) -> SansConservation:
    """Déclare `connecteur` servi sans conservation. `sauf` : les outils qui en sortent
    (des agrégats sans personne), nommés un par un."""
    if not connecteur:
        raise DeclarationInvalide("servir sans conserver quel connecteur ?")
    d = SansConservation(connecteur, frozenset(sauf), frozenset(args_empreintes))
    _SANS_CONSERVATION[connecteur] = d
    return d


def sans_conservation_de(connecteur: Optional[str]) -> Optional[SansConservation]:
    return _SANS_CONSERVATION.get(connecteur) if connecteur else None


def marque_de(outil: Optional[str]) -> Optional[LectureSensible]:
    """La déclaration de `outil` (nom CANONIQUE), ou None."""
    return _MARQUES.get(outil) if outil else None


def est_marque(outil: Optional[str]) -> bool:
    return marque_de(outil) is not None


def est_reservee(outil: Optional[str]) -> bool:
    """Marqué ET réservé (`ACCES_ADMIN_DIRECT`) : ce que ni l'agent intégré, ni le fil des
    runs, ni une écriture dans un tableau ne reçoivent. Un outil `ACCES_JOURNALISE` reste
    servi partout où il l'était : il est journalisé, pas fermé."""
    m = marque_de(outil)
    return m is not None and m.reservee


def outils_marques() -> frozenset:
    return frozenset(_MARQUES)


def args_empreintes(outil: Optional[str]) -> frozenset:
    """Les arguments de `outil` à ne jamais journaliser en clair (vide hors marque)."""
    m = marque_de(outil)
    return frozenset(m.args_empreintes) if m else frozenset()
