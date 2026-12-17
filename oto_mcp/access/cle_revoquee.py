"""The refusal of a caller whose access to a PLATFORM key was withdrawn (F-046).

`credentials_store.platform_revoke` writes the caller's scope (`user:` / `group:` /
`org:`) into the key's `meta.share_denied` — the cut an operator makes, and the one a
commerce service makes when an org's credits are used up. The walk then finds nothing,
and the resolution used to say so with the refusal of a caller who HAS no key:
"No `<x>` key configured for you. Set your own key …, or ask … to lend your org the
platform key. To connect, open <connection page>". For a revoked caller, all three
parts of that sentence point the wrong way: there was nothing to configure, the
connection page reconnects nothing that was lost, and the loan it suggests asking for
is the one that was just withdrawn. Agents do what a refusal says: a hosted agent
stopped its run and reported a disconnected account, and an alert built on that report
told the owner to reconnect an account that was connected the whole time.

This refusal says what happened: access to the shared key is withdrawn for the
caller's account, team or org; nothing of theirs is disconnected; it is served again
when the operator restores it; a key of their own serves in the meantime.
`data.code = platform_key_revoked`, `data.scope` = the grain that was revoked. It
carries NO connection page (`connect_link`): there is no account to connect.

Fail-soft like the refusal hints (`indices`): if the revocation cannot be read, the
generic refusal is raised as before — never a 500 in its place.
"""
from __future__ import annotations

import logging
from typing import Optional

from mcp.types import INVALID_PARAMS, ErrorData

from .. import links, providers
from . import heritage, platform_grant

logger = logging.getLogger(__name__)

#: `data.code` of the refusal — distinct from every "no key" refusal on purpose: the
#: gesture is not the same, and an agent branches on the code, not on the prose.
CODE = "platform_key_revoked"

# What the revoked grain is called in the sentence.
_NOUN = {"user": "account", "group": "team", "org": "org"}


def refuser_si_revoquee(cls, sub: str, active_org: Optional[int], lien_org: Optional[int],
                        porteur: str) -> None:
    """Raise `cls` (the resolver's `CredentialUnavailable`) when nothing resolved for
    `sub` BECAUSE a scope of theirs is revoked on `porteur`'s platform key; return
    otherwise, and the caller raises its generic refusal.

    The org read is the walker's (`heritage.org_des_cles`): the platform rung was
    walked for THAT org, so the revocation that emptied it is read on it too. A connector
    the registry gives no platform tier is never "revoked": a vault row left behind there
    serves no one (gate in the walker), so its `share_denied` emptied nothing."""
    con = providers.connector_for_provider(porteur)
    if con is None or "platform" not in con.auth_modes:
        return
    try:
        revoque = platform_grant.revoked_scope(
            sub, porteur, heritage.org_des_cles(sub, active_org))
    # noqa: SILENT — fail-soft refusal hint: an unreadable revocation leaves the generic refusal
    except Exception:
        logger.warning("revocation of platform key `%s` unreadable for the refusal "
                       "(fail-soft, generic refusal raised)", porteur, exc_info=True)
        return
    if revoque is None:
        return
    kind = revoque.split(":", 1)[0]
    noun = _NOUN.get(kind, kind)
    raise cls(ErrorData(
        code=INVALID_PARAMS,
        message=(
            f"Access to the platform's shared `{porteur}` key is withdrawn for your "
            f"{noun}: the platform operator revoked it (typically when the {noun}'s "
            f"credits are used up). This is NOT a disconnection — nothing of yours was "
            f"removed and reconnecting will not help; calls are served again as soon as "
            f"access is restored. Meanwhile a key of your own is served: set it"
            f"{links.ou_poser_la_cle(sub, org=lien_org, connecteur=porteur)}."),
        data={"code": CODE, "scope": kind, "retryable": False}))
