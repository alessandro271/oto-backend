"""A caller cut OFF a platform key is told so — not "no key, connect your account".

Lived: a commerce service's credit enforcement revoked an org on every platform key
it re-bills (`platform_revoke` → `meta.share_denied`) for twenty minutes. A hosted
agent's call in that window got the refusal of a caller who HAS no key — "No
`unipile` key configured for you. Set your own key …, or ask … to lend your org the
platform key. To connect, open <connection page>" — stopped as instructed on a
"disconnected account", and the owner's alert said to reconnect an account that was
connected the whole time.

Frozen here: the revocation is read on the walker's org and names its grain (`user`
beats `group` beats `org`, any key of the connector counts, the chain's refusal
counts); the refusal carries `platform_key_revoked`, says it is not a disconnection,
and carries NO connection page; without a revocation, or when it cannot be read, the
generic refusal stands (fail-soft); a connector without a platform tier is never
"revoked".
"""
from __future__ import annotations

import pytest
from mcp.types import ErrorData

from oto_mcp import access, credentials_store, grants_chain, links, providers
from oto_mcp.access import cle_revoquee, platform_grant
from oto_mcp.mcp_errors import McpError


class _Refus(McpError):
    """Stands in for the resolver's `CredentialUnavailable` (any McpError subclass)."""


def _inst(label: str, denied=()) -> dict:
    meta = {platform_grant.DENIED_META_KEY: list(denied)} if denied else {}
    return {"label": label, "share_mode": "open", "share_down": [], "share_side": [],
            "meta": meta}


@pytest.fixture
def cles(monkeypatch):
    """The platform rows of `unipile` (unchained: the vault rows decide), settable."""
    rows: list = []
    monkeypatch.setattr(credentials_store, "list_platform_instances",
                        lambda p: [dict(r) for r in rows] if p == "unipile" else [])
    monkeypatch.setattr(links, "ou_poser_la_cle", lambda sub, org=None, connecteur=None:
                        " at <your connectors page>")
    return rows


# ── which scope was revoked ──────────────────────────────────────────────────

def test_la_revocation_de_l_org_se_lit_sur_l_org_du_contexte(cles):
    cles.append(_inst("commune", denied=["org:42"]))
    assert platform_grant.revoked_scope("x", "unipile", 42) == "org:42"
    # Another org's member is not revoked: the key still serves them.
    assert platform_grant.revoked_scope("x", "unipile", 77) is None


def test_le_grain_le_plus_precis_est_nomme(cles):
    cles.append(_inst("commune", denied=["org:42", "user:x"]))
    assert platform_grant.revoked_scope("x", "unipile", 42) == "user:x"


def test_une_revocation_sur_n_importe_quelle_cle_du_connecteur_compte(cles):
    cles.extend([_inst("neuve"), _inst("ancienne", denied=["org:42"])])
    assert platform_grant.revoked_scope("x", "unipile", 42) == "org:42"


def test_une_cle_ouverte_sans_revocation_n_est_pas_revoquee(cles):
    cles.append(_inst("commune"))
    assert platform_grant.revoked_scope("x", "unipile", 42) is None


def test_le_refus_de_la_chaine_nomme_son_beneficiaire(monkeypatch):
    """A chained connector: the chain's opinion decides, the vault rows are not read."""
    monkeypatch.setattr(credentials_store, "list_platform_instances",
                        lambda p: pytest.fail("the chain had an opinion"))
    monkeypatch.setattr(grants_chain, "platform_rung", lambda s, p, o: grants_chain.ChainVerdict(
        False, "commune", grantee=("org", "42")))
    assert platform_grant.revoked_scope("x", "serper", 42) == "org:42"
    monkeypatch.setattr(grants_chain, "platform_rung", lambda s, p, o: grants_chain.ChainVerdict(
        True, "commune", grantee=("org", "42")))
    assert platform_grant.revoked_scope("x", "serper", 42) is None


# ── the refusal ──────────────────────────────────────────────────────────────

def test_le_refus_dit_la_revocation_et_ne_renvoie_pas_vers_une_connexion(cles):
    cles.append(_inst("commune", denied=["org:42"]))
    with pytest.raises(_Refus) as e:
        cle_revoquee.refuser_si_revoquee(_Refus, "x", 42, 42, "unipile")
    err: ErrorData = e.value.error
    assert err.data == {"code": "platform_key_revoked", "scope": "org", "retryable": False}
    assert "withdrawn for your org" in err.message
    assert "NOT a disconnection" in err.message
    # What the generic refusal said, and what sent an agent to reconnect:
    assert "key configured for you" not in err.message
    assert "To connect, open" not in err.message
    assert "lend your org" not in err.message
    # A key of their own still serves — that gesture is the one left.
    assert "a key of your own is served: set it at <your connectors page>" in err.message
    assert not getattr(e.value, "oto_connect", None), "no connection contract: nothing to connect"


def test_le_grain_revoque_est_dans_la_phrase(cles):
    cles.append(_inst("commune", denied=["user:x"]))
    with pytest.raises(_Refus) as e:
        cle_revoquee.refuser_si_revoquee(_Refus, "x", 42, 42, "unipile")
    assert e.value.error.data["scope"] == "user"
    assert "withdrawn for your account" in e.value.error.message


def test_sans_revocation_le_refus_generique_reste(cles):
    cles.append(_inst("commune"))
    assert cle_revoquee.refuser_si_revoquee(_Refus, "x", 42, 42, "unipile") is None


def test_une_revocation_illisible_laisse_le_refus_generique(monkeypatch, caplog):
    def _boom(*a, **k):
        raise RuntimeError("db hiccup")
    monkeypatch.setattr(access, "revoked_scope", _boom)
    assert cle_revoquee.refuser_si_revoquee(_Refus, "x", 42, 42, "unipile") is None
    assert "unreadable for the refusal" in caplog.text


def test_un_connecteur_sans_palier_plateforme_n_est_jamais_revoque(cles, monkeypatch):
    """A vault row left on a connector the registry gives no platform tier serves no one:
    its `share_denied` emptied nothing, so the refusal must not claim a revocation."""
    cles.append(_inst("commune", denied=["org:42"]))
    vrai = providers.connector_for_provider("unipile")
    assert vrai is not None and "platform" in vrai.auth_modes, "fixture premise"

    class _SansPlateforme:
        auth_modes = ("byo",)
    monkeypatch.setattr(providers, "connector_for_provider", lambda name: _SansPlateforme())
    assert cle_revoquee.refuser_si_revoquee(_Refus, "x", 42, 42, "unipile") is None
