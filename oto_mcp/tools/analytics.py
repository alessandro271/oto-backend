"""Google Analytics 4 — the person's own accounts and properties, by Google sign-in.

Tenth service of the Google account (2026-12-09): scope `analytics.readonly`, granted
from its card in one click. Reads see every GA4 account and property THEIR Google user
can open, nothing more — no key to paste, no service account to add to each property.

**One tool, `analytics(op=…)`, read-only.** Its ops are the five reads of the
service-account connector `google_analytics` — `properties`, `report`, `realtime`,
`metadata`, `key_events` = `ga4_properties`, `ga4_report`, `ga4_realtime`,
`ga4_metadata`, `ga4_key_events` — with the same arguments and the same answers: both
serve the SAME functions (`tools/google_analytics.read_*`) on the oto-core client,
built here with the account's OAuth token instead of a service account key. No `_act`:
nothing writes to GA4.

The refusals that depend on the credential are said for a Google user (no access to a
property, scope not granted, token rejected, API not enabled in the sign-in app's
project) and name this card; the others (invalid name, quota, outage) are those of
the service-account tools.
"""
from __future__ import annotations

import asyncio
from typing import Literal, Optional, get_args

from fastmcp import FastMCP
from mcp.types import INVALID_PARAMS, ErrorData

from .. import access
from ..auth import google as google_oauth
from ..mcp_errors import McpError
from . import google_analytics as ga4
from .lecture import LECTURE

_SERVICE = "analytics"
_CARD = "« Google Analytics (Google sign-in) »"
_TOKEN_TIMEOUT_S = 15
_METADATA_HINT = ("check the names with `analytics(op=\"metadata\")` (API names like "
                  "`activeUsers`, `eventName` — not the GA4 interface labels)")

_Op = Literal["properties", "report", "realtime", "metadata", "key_events"]
_OPS = get_args(_Op)


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _need(value, name: str, op: str):
    """Required argument for THIS op: the empty string and the empty list count as absent."""
    if value is None or value == "" or value == []:
        raise _bad(f"op='{op}' requires {name}")
    return value


# --- the token, per call -------------------------------------------------------

def _token_for_user(account: Optional[str] = None) -> str:
    sub = access.current_user_sub_or_raise()
    try:
        creds = google_oauth.credentials_for(sub, account=account, service=_SERVICE)
    except RuntimeError as e:
        raise _bad(str(e))
    return creds.token


async def _token(account: Optional[str] = None) -> str:
    """Off the event loop (vault read + possible refresh), with its own deadline."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_token_for_user, account),
                                      timeout=_TOKEN_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise _bad(f"Google did not respond within {_TOKEN_TIMEOUT_S}s "
                   "(token refresh) — try again.")


# --- refusals --------------------------------------------------------------------

def _upstream_message(e) -> str:
    """A GA4 refusal under the person's token → what to do next. Read from the refusal's
    class and Google's `reason`, never from the text."""
    from oto.tools.google_analytics import GA4PermissionDenied, GA4ServiceDisabled
    if isinstance(e, GA4ServiceDisabled):
        return ("A Google Analytics API is not enabled in the Google Cloud project of this "
                "platform's sign-in app: the platform's administrator enables \"Google "
                "Analytics Data API\" and \"Google Analytics Admin API\" there. Reconnecting "
                "changes nothing.")
    if isinstance(e, GA4PermissionDenied):
        if e.reason == "ACCESS_TOKEN_SCOPE_INSUFFICIENT":
            return ("This Google account has not granted Google Analytics read access: "
                    f"authorize it from the {_CARD} card.")
        quoi = e.resource or "this property"
        return (f"Your Google user has no access to {quoi} in GA4: pick a property that "
                "op='properties' returns, sign in with the Google account that has access "
                "(pass its address as `account`), or have a GA4 administrator add this user "
                "(Admin › Access management — at the account level, it covers all its "
                "properties).")
    if getattr(e, "status_code", None) == 401:
        return (f"Google rejected this account's token: reconnect it from the {_CARD} "
                "card, then retry.")
    return ga4._upstream_message(e, _METADATA_HINT)


def _run(token: str, read, *args):
    """One read, with a client built on the person's token; refusals translated."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.google_analytics import GA4Client
    try:
        return read(GA4Client(access_token=token), *args)
    except ValueError as e:
        raise _bad(str(e))
    except UpstreamHTTPError as e:
        raise _bad(_upstream_message(e))


def register(mcp: FastMCP) -> None:

    @mcp.tool(annotations=LECTURE)
    async def analytics(
        op: _Op = "properties",
        property: Optional[str] = None,
        metrics: Optional[list[str]] = None,
        dimensions: Optional[list[str]] = None,
        start_date: str = "30daysAgo",
        end_date: str = "yesterday",
        dimension_filter: Optional[dict] = None,
        metric_filter: Optional[dict] = None,
        order_by: Optional[list[str]] = None,
        limit: int = ga4._DEFAULT_LIMIT,
        offset: int = 0,
        minutes_ago: Optional[int] = None,
        kind: Literal["all", "dimensions", "metrics"] = "all",
        search: Optional[str] = None,
        include_streams: bool = False,
        full: bool = False,
        account: Optional[str] = None,
    ) -> dict:
        """Read Google Analytics 4 for the accounts and properties YOUR Google user can open (read-only).

        Take it with the person's own Google connection; with the org's service account, take the `ga4_*` tools.

        Ops — the same arguments and answers as `ga4_properties`, `ga4_report`,
        `ga4_realtime`, `ga4_metadata`, `ga4_key_events`:
        - `properties` (default; optional include_streams) → {accounts: [{account,
          name, properties: [{property, name}]}], property_count}. Call it first: the
          other ops take a `property` id from here. include_streams adds each
          property's data streams (measurement id `G-…`, site URL), refused above 25
          properties.
        - `report` (property, metrics; optional dimensions, start_date, end_date,
          dimension_filter, metric_filter, order_by, limit, offset) → a table:
          `columns` (dimensions then metrics), `rows`, `row_count`, `next_offset`
          when more remain, and `metadata` with GA4's reliability flags
          (`samplingMetadatas`, `subjectToThresholding`, `dataLossFromOtherRow`) —
          report them with the numbers. Default range = the last 30 complete days.
          API names, not UI labels: metrics `activeUsers`, `sessions`,
          `screenPageViews`, `eventCount`, `keyEvents`, `totalRevenue`; dimensions
          `date`, `eventName`, `pagePath`, `country`, `sessionDefaultChannelGroup`.
          Filters: `{"eventName": "purchase", "country": ["France", "Belgium"]}` (text =
          exact, list = any of, AND-combined) or a full GA4 FilterExpression; order_by
          `["-sessions"]` (`-` = descending).
        - `realtime` (property; optional metrics — default ["activeUsers"] —,
          dimensions, filters, order_by, limit, minutes_ago) → the last 30 minutes, a
          smaller vocabulary than `report`. No rows = nobody active, not an error.
        - `metadata` (property — `0` = the catalogue common to all —; optional kind,
          search) → API names by category; `search` returns matching entries in detail.
        - `key_events` (property) → the key events (formerly "conversions").

        Args:
            property: GA4 property id, `123456789` or `properties/123456789` — not a
                `G-…` measurement id.
            full: GA4's raw response instead of the compact view.
            account: email of the Google account to use — same choice as `_account`;
                `google_accounts` tells which ones authorized Google Analytics.
        """
        if op not in _OPS:
            raise _bad(f"op must be one of {list(_OPS)}")
        if op == "properties":
            args = (ga4.read_properties, include_streams, full)
        elif op == "report":
            args = (ga4.read_report, _need(property, "property", op),
                    _need(metrics, "metrics", op), dimensions, start_date, end_date,
                    dimension_filter, metric_filter, order_by, limit, offset, full)
        elif op == "realtime":
            args = (ga4.read_realtime, _need(property, "property", op), metrics, dimensions,
                    dimension_filter, metric_filter, order_by, limit, minutes_ago, full)
        elif op == "metadata":
            args = (ga4.read_metadata, _need(property, "property", op), kind, search, full)
        else:
            args = (ga4.read_key_events, _need(property, "property", op), full)
        token = await _token(account)
        return await asyncio.to_thread(_run, token, *args)
