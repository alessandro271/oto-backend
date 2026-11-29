"""Le journal des lectures sensibles d'une org, LU par l'outil de cette org — et la durée
de sa conservation, fixée par l'org (oto-backend#2029, `docs/lectures-sensibles.md`).

- `GET /api/service/orgs/{id}/connector-reads` : REST seule, identité de SERVICE portant
  le rôle `read_audit` (`auth/service_identity.py`), et l'org dans la liste FERMÉE que
  l'instance lie à ce client (`service_org_not_allowed` sinon). Une page de lignes
  (500 par défaut, 1000 au plus, filtre `connector`), et `curseur_suivant`, OPAQUE, à
  repasser tel quel en `after`. Sans perte : une ligne validée en retard n'est jamais
  sautée (`db/lectures_sensibles.page`).
- `GET|PUT /api/orgs/{id}/connector-reads/retention` : la durée de conservation, lue et
  posée par un administrateur de l'org — la décision du responsable de traitement. Sans
  durée posée, rien n'est purgé.
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from ..auth import service_identity
from ..db import lectures_sensibles as journal
from ._authz import ORG_ADMIN_OF, SERVICE_ROLE
from ._org_du_service import ORG_INCONNUE, org_ou_404
from ._types import (AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding,
                     cap_limit)
from .registry import CAPABILITIES

_ID = {"id": "org_id"}
LIMITE_DEFAUT = 500
LIMITE_MAX = 1000
JOURS_MAX = 3650

_CURSEUR_ILLISIBLE = DeclaredError(
    400, "invalid_cursor", "`after` illisible, tronqué, ou pris du journal d'une autre org")
_HORS_LISTE = DeclaredError(
    403, "service_org_not_allowed", "le client de service n'est pas lié à cette org")

#: Le rôle seul : l'org se juge ensuite, dans le handler, contre la liste que l'instance lie
#: au client (`exiger_org_liee`).
READ_AUDIT_SERVICE = SERVICE_ROLE(service_identity.READ_AUDIT)


def exiger_org_liee(org_id: int) -> None:
    """403 `service_org_not_allowed` si l'instance ne lie pas `org_id` au client de service
    courant — jugé AVANT d'examiner l'org (aucun oracle d'existence hors liste)."""
    client = (service_identity.current() or {}).get("client_id")
    if not client or int(org_id) not in service_identity.orgs_liees(client):
        raise AuthzDenied(403, "service_org_not_allowed",
                          f"Ce client de service n'est pas lié à l'org #{org_id}.")


# ── le curseur : opaque, il nomme son org ────────────────────────────────────

def encoder_curseur(org_id: int, xact_id: str, ligne_id: int) -> str:
    brut = json.dumps({"o": int(org_id), "x": str(xact_id), "i": int(ligne_id)},
                      separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(brut).decode().rstrip("=")


def decoder_curseur(curseur: str, org_id: int) -> tuple[str, int]:
    """→ `(xact_id, id)`, ou 400 `invalid_cursor` — jamais une panne ni un repli."""
    try:
        brut = base64.urlsafe_b64decode(curseur + "=" * (-len(curseur) % 4))
        d = json.loads(brut)
        o, x, i = int(d["o"]), str(d["x"]), int(d["i"])
        if not x.isdigit():
            raise ValueError("xact_id")
    except (binascii.Error, ValueError, TypeError, KeyError, UnicodeDecodeError) as e:
        raise AuthzDenied(400, "invalid_cursor",
                          "`after` est illisible : repasse `curseur_suivant` tel quel.") from e
    if o != int(org_id):
        raise AuthzDenied(400, "invalid_cursor",
                          f"`after` vient du journal d'une autre org que #{org_id}.")
    return x, i


# ── la route de service ──────────────────────────────────────────────────────

class ConnectorReadsInput(BaseModel):
    org_id: int
    after: Optional[str] = Field(default=None, description=(
        "Opaque cursor: `curseur_suivant` from the previous page, sent back verbatim. "
        "Omit it to read from the beginning."))
    limit: int = Field(default=LIMITE_DEFAUT, description=(
        f"Rows per page: {LIMITE_DEFAUT} by default, at most {LIMITE_MAX} (capped)."))
    connector: Optional[str] = Field(default=None, description=(
        "Only the reads of this connector."))

    @field_validator("limit")
    @classmethod
    def _cap(cls, v):
        return cap_limit(v, LIMITE_MAX, default=LIMITE_DEFAUT)


class ConnectorRead(BaseModel):
    """Une lecture sensible : UNE ligne par patient servi. Aucun contenu."""
    id: int = Field(description="Insertion sequence of the row.")
    lu_le: str = Field(description="When the read was logged (UTC, ISO 8601).")
    utilisateur_id: str = Field(description="The person's canonical account id.")
    courriel: Optional[str] = Field(default=None,
                                    description="The person's email at the time of the read.")
    token_kind: str = Field(description="`oauth` (interactive session), `user` (named "
                                        "token), or `rest` (the application's REST face).")
    outil: str = Field(description="The tool called.")
    connecteur: str = Field(description="Its connector.")
    nature: str = Field(description="What was read (declared by the tool).")
    dossier: Optional[str] = Field(default=None,
                                   description="Opaque reference of the record read.")
    patient: str = Field(description="Opaque reference of the patient served.")
    call_uid: str = Field(description="The call: every row of one call shares it.")


class ConnectorReads(BaseModel):
    """Une page du journal des lectures sensibles de l'org, dans l'ordre où les lignes
    deviennent définitives. `curseur_suivant` est à repasser tel quel en `after`, même
    sur une page vide (il reste alors celui reçu) : une page vide dit « rien de neuf pour
    l'instant », jamais « fin du journal »."""
    lignes: list[ConnectorRead]
    curseur_suivant: Optional[str] = Field(default=None, description=(
        "Cursor to send back as `after`; null only while nothing has been served yet."))


def _connector_reads(ctx: ResolvedCtx, inp: ConnectorReadsInput) -> dict:
    exiger_org_liee(inp.org_id)
    org_ou_404(inp.org_id)
    apres = decoder_curseur(inp.after, inp.org_id) if inp.after else None
    rows = journal.page(inp.org_id, apres=apres, limite=inp.limit,
                        connecteur=inp.connector or None)
    suivant = inp.after
    if rows:
        dernier = rows[-1]
        suivant = encoder_curseur(inp.org_id, dernier["xact_id"], dernier["id"])
    return {"lignes": [{k: r[k] for k in journal.COLONNES_SERVIES} for r in rows],
            "curseur_suivant": suivant}


# ── la conservation, fixée par l'org ─────────────────────────────────────────

class RetentionGetInput(BaseModel):
    org_id: int


class RetentionSetInput(BaseModel):
    org_id: int
    days: int = Field(ge=1, le=JOURS_MAX, description=(
        "How long a sensitive-read row is kept, in days; older rows are purged daily."))


class ConnectorReadsRetention(BaseModel):
    """La durée de conservation du journal des lectures sensibles de l'org. `days` nul :
    aucune durée fixée, rien n'est purgé."""
    org_id: int
    days: Optional[int] = None
    set_at: Optional[str] = None
    set_by: Optional[str] = None


def _retention(org_id: int, r: Optional[dict]) -> dict:
    r = r or {}
    return {"org_id": org_id, "days": r.get("jours"),
            "set_at": str(r["pose_le"]) if r.get("pose_le") is not None else None,
            "set_by": r.get("pose_par")}


def _retention_get(ctx: ResolvedCtx, inp: RetentionGetInput) -> dict:
    return _retention(inp.org_id, journal.conservation(inp.org_id))


def _retention_set(ctx: ResolvedCtx, inp: RetentionSetInput) -> dict:
    return _retention(inp.org_id, journal.poser_conservation(inp.org_id, inp.days, ctx.sub))


_RETENTION = "/api/orgs/{id}/connector-reads/retention"

CAPABILITIES += [
    Capability(
        key="service.org.connector_reads", handler=_connector_reads,
        Input=ConnectorReadsInput, authz=READ_AUDIT_SERVICE, mcp=None,
        Output=ConnectorReads, errors=(ORG_INCONNUE, _CURSEUR_ILLISIBLE, _HORS_LISTE),
        description="[service read_audit] The org's log of SENSITIVE READS: one row per "
                    "patient served by a marked connector tool — who, when, which tool, "
                    "opaque references, never content. Page by `after` (opaque cursor, "
                    "sent back verbatim): a row committed late is never skipped.",
        rest=RestBinding("GET", "/api/service/orgs/{id}/connector-reads", _ID)),
    Capability(
        key="org.connector_reads.retention.get", handler=_retention_get,
        Input=RetentionGetInput, authz=ORG_ADMIN_OF("org_id"), mcp=None,
        Output=ConnectorReadsRetention,
        description="How long the org keeps its log of sensitive reads (org admin).",
        rest=RestBinding("GET", _RETENTION, _ID)),
    Capability(
        key="org.connector_reads.retention.set", handler=_retention_set,
        Input=RetentionSetInput, authz=ORG_ADMIN_OF("org_id"), mcp=None,
        Output=ConnectorReadsRetention,
        description="Set how long the org keeps its log of sensitive reads, in days "
                    f"(1 to {JOURS_MAX}; org admin — the data controller's decision). "
                    "Older rows are purged daily.",
        rest=RestBinding("PUT", _RETENTION, _ID)),
]
