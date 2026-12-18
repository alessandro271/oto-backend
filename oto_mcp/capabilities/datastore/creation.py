"""Créer un ou plusieurs tableaux AU NOM d'un propriétaire, et les ranger dans un projet,
en un appel.

Avant ce module, un tableau d'org rangé dans un projet coûtait TROIS appels à un agent :
`data_create_datastore` (il naît personnel, ADR 0068), `oto_resource op=transfer` vers
l'org, `oto_project op=link`. Pour un lot de cent tableaux, trois cents appels — et le
transfert, réservé à une session de connexion (`_session_exigee`), refusait tout le
chemin à un jeton : un agent hébergé ne pouvait pas le finir du tout. La route REST
savait déjà créer au nom d'une org (`owner`) ; la face agent ne l'offrait pas.

Ce qui vit ici, et pourquoi ici :

- `proprietaire_demande` (dans `common`) — LA garde d'appartenance, partagée avec
  `POST /api/datastores` ;
- `projet_cible` — tout ce qui refuserait le lien, jugé AVANT la première création :
  projet existant, visible dans l'org de l'appel, écrit par l'appelant, et capable de
  désigner un tableau de ce propriétaire (la portée de `db.projects._portee_sql`). Un lot
  refusé à mi-chemin laisserait des tableaux créés et non rangés ; un lot refusé d'entrée
  ne laisse rien ;
- `lier` — le lien passe par le VRAI chemin d'`oto_project op=link` (`projects._project`) :
  ses gardes (écriture, contexte d'org, portée, lecture de la cible), son fil d'activité
  et le provisionnement de slot restent les siens. Écrire `db.add_project_link` ici les
  aurait contournées ;
- `creer_le_lot` — la boucle, et le reçu d'un lot.

⚠️ **Le propriétaire reste EXPLICITE** (ADR 0068) : ni `_org=` ni `_project=` ne le
décident. Sans `owner`, le tableau naît personnel, comme avant — `project_id` ne change
rien au propriétaire, il range.

⚠️ La face REST n'offre ni `project_id` ni le lot : seule la face agent payait les trois
appels. Le jour où elle en a besoin, elle appelle `creer_le_lot`, pas une seconde boucle.
"""
from __future__ import annotations

import dataclasses
import logging
from typing import Optional

from ... import ownership
from ...db import projects as db_projects
from ...datastore.core import DatastoreExists
from ...datastore.registre import avertissement_de_lot
from .. import _portee
from .._authz import SUB_ONLY
from .._types import AuthzDenied, RawCtx, ResolvedCtx

logger = logging.getLogger(__name__)


def contexte_agent(sub: str) -> ResolvedCtx:
    """Le contexte que l'adaptateur MCP d'une capacité aurait posé : la règle
    `SUB_ONLY` (org de l'appel, rôle), et le canal `mcp` — c'est lui qui fait observer
    une naissance chez l'org (ADR 0068 §4) et que les gardes du projet relisent."""
    return dataclasses.replace(SUB_ONLY(RawCtx(sub=sub)), channel="mcp")


def projet_cible(ctx: ResolvedCtx, project_id: int, owner_type: Optional[str],
                 owner_id: str, *, context_org: Optional[int]) -> dict:
    """Le projet où ranger les tableaux, vérifié AVANT toute création — ou un refus.

    Les mêmes gardes que celles qu'`oto_project op=link` jouera ensuite, dans le même
    ordre : projet connu (404 `unknown_project`), visible dans l'org de l'appel (403
    `wrong_org_context`, avec l'org à passer en `_org`), écrit par l'appelant (403
    `forbidden`). Puis la PORTÉE : un projet ne désigne qu'un tableau de son org (de
    son org, d'une équipe de son org, ou personnel créé dans son org) — un tableau d'une
    autre org serait créé, puis son lien refusé (`target_out_of_scope`). D'où le refus
    d'entrée, 400 `owner_not_in_project_org`, qui nomme l'org du projet."""
    from .. import projects as P

    row = db_projects.get_project_by_id(int(project_id))
    if row is None:
        raise AuthzDenied(404, "unknown_project", f"Project #{project_id} not found.")
    P._require_active_org_visible(ctx, row)
    if not ownership.can_access(ctx.sub, P.RTYPE, str(project_id), "write"):
        raise AuthzDenied(403, "forbidden",
                          f"You cannot write project #{project_id}: nothing was created.")
    ot = owner_type or "user"
    if not db_projects.portee_admet_un_tableau_neuf(int(project_id), ot, owner_id,
                                                    context_org_id=context_org):
        orgs = db_projects.orgs_du_projet(int(project_id))
        qui = {"org": f"organization {owner_id}", "group": f"team {owner_id}"}.get(
            ot, f"you, created under organization {context_org}")
        ou = f"organization {orgs[0]}" if orgs else "no organization"
        remede = (f"Pass `owner={{\"type\": \"org\", \"id\": {orgs[0]}}}` (or "
                  f"`_org={orgs[0]}` for personal tables), or" if orgs else "Use")
        raise AuthzDenied(
            400, "owner_not_in_project_org",
            f"Project #{project_id} belongs to {ou}; a table owned by {qui} is outside "
            f"it, so its link would be refused. Nothing was created. {remede} a project "
            "of the table's organization.")
    return row


def lier(ctx: ResolvedCtx, project_id: int, ns_id: int) -> None:
    """Range le tableau dans le projet par le chemin d'`oto_project op=link`. Lève
    l'`AuthzDenied` de ce chemin tel quel."""
    from .. import projects as P

    P._project(ctx, P.ProjectInput(op="link", project_id=int(project_id),
                                   target_type="tableau", target_ref=str(ns_id)))


def creer(ctx: Optional[ResolvedCtx], store, nom: str, *, schema: Optional[dict],
          owner_type: Optional[str], owner_id: str) -> dict:
    """Une création — la réponse du store, telle quelle. Lève comme le store
    (`DatastoreExists`, `ValueError` d'un schéma refusé).

    Une naissance chez l'org ou l'équipe par un agent est OBSERVÉE (ADR 0068 §4, le
    pendant d'`oto_project op=create owner_type=org`) : le geste est explicite, et il
    rend un contenu lisible par d'autres."""
    out = store.create_datastore(nom, owner_type=owner_type,
                                 owner_id=owner_id if owner_type else None, schema=schema)
    if ctx is not None and owner_type in ("org", "group"):
        _portee.observer(ctx, ressource_type=ownership.TYPE_RESSOURCE_DATASTORE,
                         ressource_id=out["ns_id"], ressource_nom=nom, vers=owner_type,
                         geste=f"data_create_datastore owner_type={owner_type}",
                         cible=str(owner_id))
    return out


def lien_refuse(project_id: int, ns_id: int, e: AuthzDenied) -> dict:
    """Ce que rend un tableau CRÉÉ dont le lien a été refusé : il reste, et le geste qui
    le range est nommé — le recréer prendrait `datastore_exists`."""
    return {"link_status": "failed", "code": e.code,
            "error": (f"{e.message or e.code} — the table WAS created (ns_id {ns_id}) and "
                      f"stays; do not recreate it. Link it with `oto_project(op='link', "
                      f"project_id={project_id}, target_type='tableau', "
                      f"target_ref='{ns_id}')`.")}


def _echec(entree: dict, code: str, error: str) -> dict:
    return {**entree, "ok": False, "code": code, "error": error, "link_status": "skipped"}


def creer_le_lot(ctx: Optional[ResolvedCtx], store, elements: list[dict], *,
                 owner_type: Optional[str], owner_id: str,
                 project_id: Optional[int]) -> dict:
    """Crée chaque tableau du lot (déjà validé), puis le range dans le projet.

    Un échec PAR TABLEAU (nom déjà pris, schéma refusé, lien refusé) n'arrête pas le
    lot : il se dit dans son résultat. Le reçu reste léger — ni schéma ni URL par
    tableau, cent fois.

    `ok` = tout ce qui était demandé pour CE tableau a eu lieu : créé, et rangé si
    `project_id`. Un `ok: false` qui porte un `ns_id` est un tableau CRÉÉ dont le lien a
    échoué : il existe, son `error` dit comment le ranger. `failed` compte les `ok:
    false`, `created` les tableaux créés, `linked` ceux rangés.

    Une panne imprévue (base perdue) arrête le lot : ce qui a été créé jusque-là est
    rendu, les suivants sont marqués `not_attempted`, et `aborted` le dit — un lot de
    cent tableaux interrompu sans reçu laisserait l'appelant deviner lesquels existent."""
    resultats: list[dict] = []
    avertissement = None
    interrompu: Optional[dict] = None
    for i, el in enumerate(elements):
        nom = el["datastore"]
        entree = {"datastore": nom, "owner_type": owner_type or "user", "owner_id": owner_id}
        if interrompu is not None:
            resultats.append(_echec(entree, "not_attempted",
                                    "the batch stopped before this table"))
            continue
        try:
            out = creer(ctx, store, nom, schema=el.get("schema"),
                        owner_type=owner_type, owner_id=owner_id)
        except DatastoreExists:
            resultats.append(_echec(entree, "datastore_exists",
                                    f"`{nom}` already exists for this owner — not created."))
            continue
        except ValueError as e:
            # Le schéma de naissance refusé (oto#124) : le store a retiré le tableau.
            resultats.append(_echec(entree, "invalid_schema",
                                    f"{e} — the table `{nom}` was NOT created."))
            continue
        except Exception as e:  # noqa: BLE001 — journalisé, et le reçu dit l'arrêt
            logger.exception("data_create_datastore : lot interrompu au tableau %d", i)
            interrompu = {"at": i, "datastore": nom, "error": type(e).__name__}
            resultats.append(_echec(entree, "internal_error",
                                    "unexpected failure — the batch stopped here"))
            continue
        # L'avertissement de portée nomme le tableau qu'il vise : cent fois le même
        # paragraphe ferait le reçu. Il se dit UNE fois pour le lot.
        if out.pop("avertissement", None) and avertissement is None:
            avertissement = avertissement_de_lot()
        r = {"datastore": nom, "ok": True, "ns_id": out["ns_id"],
             "owner_type": out["owner_type"], "owner_id": out["owner_id"],
             "link_status": "not_requested"}
        if out.get("warning"):
            r["warning"] = out["warning"]
        if project_id is not None:
            try:
                lier(ctx, project_id, out["ns_id"])
                r["link_status"] = "linked"
            except AuthzDenied as e:
                r.update(ok=False, **lien_refuse(project_id, out["ns_id"], e))
            except Exception as e:  # noqa: BLE001 — journalisé, et le reçu dit l'arrêt
                logger.exception("data_create_datastore : lien interrompu au tableau %d", i)
                interrompu = {"at": i, "datastore": nom, "error": type(e).__name__}
                r.update(ok=False, **lien_refuse(project_id, out["ns_id"],
                                                 AuthzDenied(500, "internal_error")))
        resultats.append(r)
    recu = {"results": resultats,
            "created": sum(1 for r in resultats if "ns_id" in r),
            "linked": sum(1 for r in resultats if r["link_status"] == "linked"),
            "failed": sum(1 for r in resultats if not r["ok"])}
    if project_id is not None:
        recu["project_id"] = int(project_id)
    if avertissement:
        recu["avertissement"] = avertissement
    if interrompu is not None:
        recu["aborted"] = interrompu
    return recu
