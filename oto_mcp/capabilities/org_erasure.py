"""`service.org.erasure` — effacer une org, entière (RGPD art. 17), sur commande du back de
l'exploitant.

Le cœur ne connaît ni plan ni paiement : le back de l'exploitant RÉSILIE l'abonnement,
PUIS commande l'effacement par cette route de service (décision du 01/12/2026, une seule
route, un seul geste). Le cycle (`docs/effacement-d-org.md`) :

1. **commander** (`op=request`) — le périmètre est vérifié (refus nommés), figé, l'org est
   suspendue sur-le-champ et la purge fixée au terme du délai de grâce ;
2. **annuler** (`op=cancel`) — tant que la purge n'a pas commencé ; la suspension posée
   par la commande est levée ;
3. **purger** — le travail de fond `oto-mcp maintenance effacements`, jamais une requête.

`op=plan` dit ce qui partirait, `op=status` la dernière demande de l'org et son reçu.

⚠️ **Un geste de service, jamais d'un agent ni d'un compte.** Aucune face MCP ; la face
REST est réservée à l'identité de service `commerce` (`COMMERCE_SERVICE`), sous
`/api/service/` : c'est au back de l'exploitant de recueillir et de vérifier la demande
de son client.
"""
from __future__ import annotations

import logging
from typing import Literal, Optional

from pydantic import BaseModel

from .. import org_store, org_suspension
from ..db import _connect
from ..effacement import demandes, purge, travail
from ..effacement.perimetre import EffacementRefuse, Instantane, figer
from ._authz import COMMERCE_SERVICE
from ._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from .registry import CAPABILITIES

logger = logging.getLogger(__name__)

_PLAFOND_DU_PLAN = 100_000
_MOTIF_MAX = 500
_MOTIF_DE_SUSPENSION = org_suspension.MOTIF_EFFACEMENT + " (demande #{id})"


class OrgErasureInput(BaseModel):
    op: Literal["plan", "request", "cancel", "status"]
    org_id: int
    # op=request : la référence de la demande chez l'exploitant (gardée sur la demande).
    reason: Optional[str] = None


class ErasureView(BaseModel):
    """Une demande d'effacement."""
    id: int
    org_id: int
    state: str
    reason: Optional[str] = None
    requested_at: Optional[str] = None
    scheduled_for: Optional[str] = None
    cancelled_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    last_error: Optional[str] = None
    plan: Optional[dict] = None
    receipt: Optional[dict] = None


class OrgErasureOut(BaseModel):
    org_id: int
    # op=plan : ce que l'effacement ferait (comptes par action et par table, bornés).
    plan: Optional[dict] = None
    # op=request|cancel|status : la demande (la dernière, pour status ; None = aucune).
    erasure: Optional[ErasureView] = None


def _vue(d: Optional[dict]) -> Optional[dict]:
    if not d:
        return None
    return {k: d.get(k) for k in ErasureView.model_fields}


def _refus(e: EffacementRefuse) -> AuthzDenied:
    """Le refus du périmètre, servi tel quel : son code, sous son statut."""
    if e.code == "unknown_org":
        return AuthzDenied(404, e.code, str(e))
    return AuthzDenied(409, e.code, str(e))


def _plan(inst: Instantane) -> dict:
    with _connect() as conn:
        return purge.plan(conn, inst, plafond=_PLAFOND_DU_PLAN)


def _figer(org_id: int) -> Instantane:
    try:
        with _connect() as conn:
            return figer(conn, org_id)
    except EffacementRefuse as e:
        raise _refus(e) from e


def _ouvert() -> None:
    """Une instance qui ne purge pas (`OTO_EFFACEMENTS` absente) n'accepte aucune
    commande : l'org serait suspendue sans jamais être effacée."""
    if not travail.actif():
        raise AuthzDenied(409, "erasure_disabled",
                          "L'effacement d'org n'est pas ouvert sur cette instance.")


def _org_erasure(ctx: ResolvedCtx, inp: OrgErasureInput) -> dict:
    if inp.op == "status":
        return {"org_id": inp.org_id, "erasure": _vue(demandes.derniere(inp.org_id))}
    if inp.op == "plan":
        return {"org_id": inp.org_id, "plan": _plan(_figer(inp.org_id))}
    if inp.op == "cancel":
        d = demandes.vivante(inp.org_id)
        if d is None:
            raise AuthzDenied(404, "no_pending_erasure", "Aucun effacement en cours pour cette org.")
        if d["state"] == "running":
            raise AuthzDenied(409, "erasure_running",
                              "La purge a commencé : elle ne s'annule plus.")
        annulee = demandes.annuler(d["id"], by=ctx.sub)
        if annulee is None:
            raise AuthzDenied(409, "erasure_running", "La purge vient de commencer.")
        etat = org_store.get_org_suspension(inp.org_id)
        if etat and etat.get("suspended_reason") == _MOTIF_DE_SUSPENSION.format(id=d["id"]):
            org_store.resume_org(inp.org_id)
            org_suspension.invalider()
        logger.warning("effacement %s annulé org=%s par=%s", d["id"], inp.org_id, ctx.sub)
        return {"org_id": inp.org_id, "erasure": _vue(annulee)}
    # op=request
    _ouvert()
    motif = (inp.reason or "").strip() or None
    if motif and len(motif) > _MOTIF_MAX:
        raise AuthzDenied(400, "reason_too_long", f"`reason` dépasse {_MOTIF_MAX} caractères.")
    inst = _figer(inp.org_id)
    try:
        d = demandes.programmer(org_id=inp.org_id, reason=motif, requested_by=ctx.sub,
                                snapshot=inst.vers_json(), plan=_plan(inst))
    except demandes.DemandeEnConflit as e:
        raise AuthzDenied(409, e.code, str(e)) from e
    org_store.suspend_org(inp.org_id, by=ctx.sub,
                          reason=_MOTIF_DE_SUSPENSION.format(id=d["id"]))
    org_suspension.invalider()
    logger.warning("effacement %s commandé org=%s par=%s, purge le %s", d["id"], inp.org_id,
                   ctx.sub, d["scheduled_for"])
    return {"org_id": inp.org_id, "erasure": _vue(d)}


CAPABILITIES += [
    Capability(
        key="service.org.erasure", handler=_org_erasure, Input=OrgErasureInput,
        Output=OrgErasureOut, authz=COMMERCE_SERVICE, mcp=None,
        errors=(
            DeclaredError(404, "unknown_org", "aucune org ne porte cet id"),
            DeclaredError(404, "no_pending_erasure", "op=cancel sans effacement en cours"),
            DeclaredError(400, "reason_too_long", f"`reason` dépasse {_MOTIF_MAX} caractères"),
            DeclaredError(409, "erasure_pending", "op=request alors qu'une demande vit déjà"),
            DeclaredError(409, "erasure_running", "op=cancel alors que la purge a commencé"),
            DeclaredError(409, "already_erased", "l'org est déjà effacée"),
            DeclaredError(409, "operator_account", "un compte d'opérateur n'a que cette org"),
            DeclaredError(409, "tenant_admin_account",
                          "un compte d'admin de tenant n'a que cette org"),
            DeclaredError(409, "erasure_disabled", "l'instance ne purge pas (`OTO_EFFACEMENTS`)"),
        ),
        description=(
            "[service commerce] Permanently erase an org (GDPR art. 17), once its plan is "
            "cancelled: the core checks no subscription. op=plan → what would be erased, "
            "kept (accounting records) or anonymised, counted per table (bounded). "
            "op=request → the org is suspended now and erased after the grace period "
            "(`reason`: the request's reference, optional). op=cancel → cancels it until "
            "the purge starts (lifts the suspension it set). op=status → the latest "
            "request, with its receipt."),
        rest=RestBinding("POST", "/api/service/orgs/{id}/erasure", {"id": "org_id"}),
    ),
]


# ── le commerce : suivre, effacer sa part, acquitter ─────────────────────────

class CommerceErasuresInput(BaseModel):
    limit: int = 100


class CommerceErasure(BaseModel):
    id: int
    org_id: int
    state: str
    scheduled_for: Optional[str] = None
    finished_at: Optional[str] = None


class CommerceErasuresOut(BaseModel):
    erasures: list[CommerceErasure]


def _pour_le_commerce(ctx: ResolvedCtx, inp: CommerceErasuresInput) -> dict:
    return {"erasures": demandes.pour_le_commerce(max(1, min(inp.limit, 500)))}


class CommerceAckInput(BaseModel):
    erasure_id: int


class CommerceAckOut(BaseModel):
    erasure_id: int
    acknowledged: bool


def _acquitter(ctx: ResolvedCtx, inp: CommerceAckInput) -> dict:
    ok = demandes.commerce_a_efface(inp.erasure_id)
    if not ok:
        raise AuthzDenied(409, "erasure_not_done",
                          "Seul un effacement terminé (`done`) s'acquitte.")
    return {"erasure_id": inp.erasure_id, "acknowledged": True}


CAPABILITIES += [
    Capability(
        key="service.org.erasures", handler=_pour_le_commerce, Input=CommerceErasuresInput,
        Output=CommerceErasuresOut, authz=COMMERCE_SERVICE, mcp=None,
        description=(
            "[service commerce] Org erasures commerce has not acknowledged yet. Its plan "
            "is already cancelled: `scheduled` → nothing to do, still cancellable; "
            "`running` → nothing to do, the purge has started; `done` → erase commerce's "
            "own data for the org, then acknowledge it."),
        rest=RestBinding("GET", "/api/service/org-erasures"),
    ),
    Capability(
        key="service.org.erasure_ack", handler=_acquitter, Input=CommerceAckInput,
        Output=CommerceAckOut, authz=COMMERCE_SERVICE, mcp=None,
        errors=(DeclaredError(409, "erasure_not_done", "l'effacement n'est pas terminé"),),
        description=("[service commerce] Acknowledge that commerce erased its own data for a "
                     "`done` org erasure."),
        rest=RestBinding("POST", "/api/service/org-erasures/{id}/commerce-erased",
                         {"id": "erasure_id"}),
    ),
]
