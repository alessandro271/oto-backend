"""Le quota de résolutions DNS par org : la clé que l'hôte pose autour de chaque exécution.

La garde d'URL de la lib de connecteurs (`oto.tools.common.url_guard`, depuis oto-core v1.274.0) borne les fils de
résolution DNS d'un processus : `MAX_RESOLUTION_THREADS` en tout, `MAX_RESOLUTIONS_PER_DOMAIN` par domaine
enregistrable, et `MAX_RESOLUTIONS_PER_SCOPE` par CLÉ posée par l'hôte (`url_guard.resolution_scope`). Sans clé,
seuls les deux premiers plafonds s'appliquent : les résolutions d'une seule org pouvaient occuper toutes les places
du processus, et celles des autres étaient refusées jusqu'à l'expiration des délais. Le transport épinglé de ce
dépôt résout par la même garde (`egress.resolved_addresses`) : il suit les mêmes plafonds, clé comprise.

**La clé** (`cle`) : l'org de l'exécution (`str(org_id)`) ; à défaut le compte (`sub:<sub>`) ; à défaut un service
de fond nommé (`service:<nom>`) ; à défaut `anonyme`. La lib ne la journalise jamais.

**Le compte** (depuis oto-core v1.276.0) : une personne agit dans plusieurs orgs, chacune avec son quota ; la lib borne
aussi les résolutions d'un même compte, toutes orgs confondues (`url_guard.MAX_RESOLUTIONS_PER_ACCOUNT`), sous une
seconde clé, le `sub` de la personne (`resolution_scope(cle, account=sub)`). Il est posé UNE fois, par le plus haut
bloc qui connaît le sub (`sous_la_cle(valeur, compte=sub)`, `portee(org, sub)`) : sous un compte déjà en place, un bloc
imbriqué en hérite, même s'il nomme un autre sub — c'est la personne qui a ouvert l'exécution qui paie. Sans sub
(services de fond, appels système, MCP anonyme), aucun compte n'est posé.

**Limite acceptée** : sur le MCP anonyme d'un projet, la clé est l'org propriétaire du projet. Si un outil exposé
résout un hôte choisi par l'appelant, un appelant anonyme peut occuper les 16 places de cette org
(`url_guard.MAX_RESOLUTIONS_PER_SCOPE`) ; seule cette org en est touchée, les autres gardent les leurs.

**Où elle est posée** — autour de chaque exécution qui peut atteindre un connecteur :
- un appel d'outil MCP (`middleware.call_context.CallContextMiddleware`), l'org que l'appel a résolue, et le compte
  du jeton : le plus haut bloc qui connaît le sub, dont tous les autres héritent pendant l'appel ;
- un appel relayé (`tools.meta.executer_cible` : `oto_call`, recettes, fonctions, cascades, agent intégré), l'org
  que la cible résout ;
- une capacité, en MCP comme en REST (`capabilities._execution.execute`), l'org de son contexte résolu ;
- les retours OAuth (`auth.flow.complete`), les liens scellés (`api.wttj`, `api.pennylane_firm`), les tranches de
  `jev_rows` (`jev_jobs_worker`), l'envoi différé d'emails (`scheduler`), la copie des images connues
  (`images_connues_worker`, service sans org).
Le déclencheur de runs (`runner_tick`) n'exécute rien : il enfile, et le runner rappelle le serveur en MCP.

**Les fils.** La clé est une `ContextVar` : une tâche asyncio, `asyncio.to_thread` et `run_in_threadpool` en
héritent ; un fil lancé à la main (`threading.Thread`, `submit` ou `map` d'un exécuteur, `run_in_executor`) n'en
hérite pas et reçoit `dans_le_contexte(fn)`.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
from typing import Callable, Iterator, Optional, TypeVar

from oto.tools.common import url_guard

T = TypeVar("T")

#: La clé d'une exécution sans org, sans compte et sans service nommé.
ANONYME = "anonyme"


def cle(org_id: Optional[int], sub: Optional[str] = None, *, service: Optional[str] = None) -> str:
    """La clé du quota : l'org, à défaut le compte, à défaut le service, à défaut `ANONYME`."""
    if org_id is not None:
        return str(int(org_id))
    if sub:
        return f"sub:{sub}"
    if service:
        return f"service:{service}"
    return ANONYME


def cle_de(sub: Optional[str]) -> str:
    """Sync (base) : la clé de `sub` dans l'org sous laquelle il agit (`access.current_org`, la même résolution que
    celle des clés de connecteur), axes d'appel compris."""
    from . import access
    return cle(access.current_org(sub), sub)


def cle_de_l_appel() -> str:
    """Sync (base) : la clé de l'appel courant, pour l'identité du jeton."""
    from .auth.hooks import current_user_sub_from_token
    return cle_de(current_user_sub_from_token())


@contextlib.contextmanager
def sous_la_cle(valeur: str, *, compte: Optional[str] = None) -> Iterator[None]:
    """Pose `valeur` pour les résolutions du bloc et rend la précédente en sortie. `compte` (le sub de la personne)
    n'est posé que si aucun compte n'est déjà en place : le compte se pose une fois, au plus haut bloc, et les blocs
    imbriqués en héritent ; sans `compte`, le compte en place reste, aucun compris."""
    if compte and url_guard.RESOLUTION_ACCOUNT.get() is None:
        with url_guard.resolution_scope(valeur, account=compte):
            yield
        return
    with url_guard.resolution_scope(valeur):
        yield


@contextlib.contextmanager
def portee(org_id: Optional[int], sub: Optional[str] = None, *,
           service: Optional[str] = None) -> Iterator[None]:
    """La clé de `org_id` (à défaut `sub`, puis `service`) pour les résolutions du bloc, et le compte `sub` s'il
    n'y en a pas déjà un (`sous_la_cle`). Sans org, sous une clé déjà posée, la clé posée reste : une capacité dont le
    contexte ne porte pas d'org ne défait pas l'org de l'appel."""
    en_place = url_guard.RESOLUTION_SCOPE.get()
    valeur = en_place if org_id is None and en_place is not None else cle(org_id, sub, service=service)
    with sous_la_cle(valeur, compte=sub):
        yield


def dans_le_contexte(fn: Callable[..., T]) -> Callable[..., T]:
    """`fn`, lancée dans une copie du contexte de l'APPELANT (clé du quota comprise), une copie par appel : à passer
    à `submit`, `map` ou `threading.Thread`, qui ne recopient pas le contexte. Le contexte se lit ici, dans le fil
    qui soumet, jamais dans le fil qui exécute."""
    contexte = contextvars.copy_context()

    @functools.wraps(fn)
    def lance(*args, **kwargs):
        return contexte.copy().run(fn, *args, **kwargs)
    return lance
