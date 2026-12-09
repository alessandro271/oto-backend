"""Registry declaration of the `analytics` connector — Google Analytics 4, on the Google account.

Single home of its entry: `providers/__init__.py` AGGREGATES it. The shape common
to the Google services lives at the account carrier (`providers/google.service`) —
here, what distinguishes THIS one (tenth service, 2026-12-09).
"""
from __future__ import annotations

from .google import service

# GA4 by Google sign-in: the person authorises THIS service on their Google account, from
# this card (scope `analytics.readonly` alone, incremental authorisation, never added to
# the account's consent); reads see every GA4 account and property THEIR Google user can
# open — an agency user who is Viewer on many client accounts reads them all, without a
# service account added to each one. The other way in — a service account an admin sets
# once for the org — stays the connector `google_analytics` (one access, one connector:
# two cards, as Search Console).
#
# ⚠️ Ships CLOSED, like every new connector (deny-by-default master switch,
# `connectors/activation.py`): the OAuth project that serves the Google sign-in must first
# declare `analytics.readonly` in its Data Access (verified if Google requires it) and
# enable the Analytics Admin and Data APIs, otherwise Google refuses the consent. Open it
# platform-wide, or for one org to try it, once that is done.
CONNECTOR = service(
    "analytics",
    label="Google Analytics (Google sign-in)",
    help="your GA4 accounts and properties — reports, realtime, dimensions and metrics, "
         "key events; scope `analytics.readonly`, granted on your Google account. "
         "Read-only",
    href="https://analytics.google.com",
)

CATEGORY = "Marketing & SEO"
LOGO_DOMAIN = "analytics.google.com"
DESCRIPTION = (
    "Google Analytics 4, on your Google account: one click to sign in with Google, then "
    "read every GA4 account and property you can open — reports over a period, realtime, "
    "the catalogue of dimensions and metrics, key events. No service account to add to "
    "each property. Read-only: nothing is ever written to GA4."
)
