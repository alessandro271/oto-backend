"""TheirStack — job postings by employer + technologies used (ERP…).

Wraps `oto.tools.theirstack.client.TheirStackClient` (API v1, Bearer). Keyed
`api_key`, **BYO or platform key**: `auth_modes = {byo_user, byo_org, platform}`
since oto-backend#405 — TheirStack is commodity data, hence resellable,
unlike the CRMs/ATSs which stay byo-only. TheirStack bills per credit,
per record returned.
⚠️ This docstring said "byo-only" until 2026-09-09, several weeks AFTER
#405 opened platform mode. The registry (`providers.REGISTRY`) is the source
of truth, not this text — the contradiction led to the wrong conclusion that the
two TheirStack lines on the website ("Get hiring signals", "tech stack") could not be sold.
The platform tier stays **grant-only** (`default_quota=0,
platform_key_open=False`): an org only gets in through an explicit grant.

Three operations, read-only:
- `theirstack_jobs_search`: the job postings published by one or more companies (or by
  country / title / tech) — the "who is hiring what, where, since when" signal.
- `theirstack_companies_search`: the firmographic record + the detected technologies
  (technographics: ERP, CRM, e-commerce…) of named or filtered companies.
- `theirstack_catalog`: name → id lookups (industries, locations) for the id-based
  filters TheirStack now asks for (`industry_id_or`, `job_location_or`). Free: no record
  is bought, so it notes no quantity and debits nothing.

Deprecated upstream (TheirStack request, 12/2026): `industry_or`/`industry_not` (names),
`job_location_pattern_or`/`_not` (regex) and `order_by` on jobs search. The first two
still work upstream and pass through `extra` untouched (no auto-translation yet); the
docstrings never recommend them. `order_by` is stripped from jobs search (with a warning
in the response): it is the one TheirStack asked integrators to stop sending.

The agent-facing contract is PROJECTED by default (what a sourcing sweep reads:
company, title, date, url, location / name, domain, headcount, industry, technologies);
`full=True` returns the whole TheirStack record (description, salaries, hiring_team,
company_object…). The typed filters cover everyday use; `extra` (merged LAST,
it wins) opens up the whole vendor DSL without breaking the tool's schema.

Billing: the credit is counted per COMPANY record returned — one company credit
"unlocks" all the jobs + technologies + firmographics of that company.
The OpenAPI spec (17/08/2026) prices it in API credits: 1 per job returned on
jobs/search, 3 per company on companies/search — in both cases `limit` bounds
the spend, and `metadata.truncated_*` says what was NOT returned for lack of credits.
TheirStack returns NO counter of credits consumed: every response carries
`credits_estimes`, our estimate from this rate card (oto#174), labelled as such.
Partial coverage on SMEs (≈ 8% of the small French wholesalers seen in the
pilot): `data: []` is a NORMAL result, not an error — do not retry.

Calls to the client are written out in plain sight (`_client().search_jobs(…)`): that is what
makes them verifiable by the version-skew probe (`test_tools_client_methods_exist`).
"""
from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, output_projection, session_org
from .lecture import LECTURE
from ..connectors import verify as connector_verify

log = logging.getLogger(__name__)

# What a sourcing sweep reads on a job / a company (`full=True` returns everything).
_JOB_FIELDS = ("company", "job_title", "date_posted", "url", "location")
_COMPANY_FIELDS = ("name", "domain", "employee_count", "industry", "technology_names")
# What a name → id lookup needs (`theirstack_catalog`, `full=True` returns everything).
_CATALOG_FIELDS = {
    "industries": ("industry_id", "industry", "hierarchy"),
    "locations": ("id", "display_name", "country_code", "feature_code"),
}


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _upstream_message(e) -> str:
    status = e.status_code
    if status in (401, 403):
        return (f"TheirStack rejected the API key (HTTP {status}) — check the key "
                "configured on this connector (TheirStack: Settings → API keys).")
    if status == 402:
        return ("TheirStack: credits exhausted or plan insufficient (402) — top up the "
                "account, or reduce `limit`.")
    if status == 422:
        return (f"TheirStack rejected the filters (422): {e.body} — jobs_search requires at "
                "least one of posted_at_max_age_days / posted_at_gte / posted_at_lte / "
                "company_names (company_name_or) / company_domain_or / company_linkedin_url_or; "
                "the field names in `extra` must be those of the TheirStack DSL.")
    if status == 429:
        return "TheirStack: too many requests (429) — retry in a moment."
    if status in (500, 502, 503, 504):
        return f"TheirStack is temporarily unavailable (HTTP {status}) — retry later."
    return f"TheirStack rejected the request (HTTP {status}): {e.body}"


def _verify(fields: dict, config: dict | None = None) -> dict:  # noqa: ARG001
    """"Test the connection" probe — covers `auth+quota`: the credit balance is
    the FREE authenticated call (a search, even `limit=1`, would spend
    credits). The balance used to be read then THROWN AWAY: an empty account kept a green probe.

    Documented response (`GET /v0/billing/credit-balance`): `api_credits`,
    `used_api_credits`, `ui_credits`, `used_ui_credits`, `earliest_expiration`.
    `api_credits` is the ALLOCATION, not what remains: an empty account answered
    `api_credits=1700, used_api_credits=1700` and kept a green probe (oto
    signal #1189). So the account is empty when `used_api_credits >= api_credits` — or
    when the allocation is zero, if `used_api_credits` is missing.
    """
    from oto.tools.theirstack.client import TheirStackClient

    solde = TheirStackClient(api_key=fields["key"]).credit_balance()
    brut = solde if isinstance(solde, dict) else {}
    api = connector_verify.nombre_lu(brut.get("api_credits"))
    used = connector_verify.nombre_lu(brut.get("used_api_credits"))
    # A MISSING usage leaves the allocation as the balance; a usage that is THERE but
    # unreadable must not be dropped silently — the balance would read as untouched.
    if api is None or (used is None and brut.get("used_api_credits") is not None):
        raise RuntimeError(
            f"TheirStack answered without a readable API credit balance: {str(solde)[:200]}")
    restant = api - used if used is not None else api
    if restant <= 0:
        raise connector_verify.QuotaEpuise(
            "The TheirStack key is good, but the account has no API credits left "
            f"({used if used is not None else '?'} used out of {api}). "
            "Top up the account at TheirStack — reconnecting would change nothing.")
    return {"quota": {"api_credits": api,
                      "used_api_credits": used,
                      "restant": restant,
                      "unite": "API credits"}}


def _clean_names(names: Optional[list[str]], what: str) -> list[str]:
    if names is None:
        return []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise _bad(f"`{what}` must be a list of strings.")
    return [n.strip() for n in names if n and n.strip()]


#: `employment_statuses_or` (TheirStack `Commitment` enum, OpenAPI 14/12/2026).
_EMPLOYMENT_STATUSES = frozenset({
    "full_time", "part_time", "temporary", "internship", "contract", "freelance",
    "co_founder", "apprenticeship", "seasonal", "volunteer", "other"})
#: `company_type` (jobs + companies search).
_COMPANY_TYPES = frozenset({"recruiting_agency", "direct_employer", "all"})

_ORDER_BY_WARNING = (
    "`order_by` is deprecated by TheirStack on jobs search and was NOT sent: results "
    "come in TheirStack's default order (most recent first).")


def _check_enum(values: list[str], allowed: frozenset, what: str) -> list[str]:
    bad = sorted({v for v in values if v not in allowed})
    if bad:
        raise _bad(f"`{what}`: unknown value(s) {bad} — allowed: {sorted(allowed)}.")
    return values


def _common_filters(payload: dict, company_type: Optional[str],
                    company_description_pattern_or: Optional[list[str]],
                    company_description_pattern_not: Optional[list[str]],
                    company_description_pattern_accent_insensitive: Optional[bool]) -> None:
    """The typed filters shared by jobs and companies search. Unset → no key (the
    payload stays exactly what it was before these arguments existed)."""
    if company_type is not None:
        if company_type not in _COMPANY_TYPES:
            raise _bad(f"`company_type` must be one of {sorted(_COMPANY_TYPES)}, "
                       f"not {company_type!r}.")
        payload["company_type"] = company_type
    inc = _clean_names(company_description_pattern_or, "company_description_pattern_or")
    exc = _clean_names(company_description_pattern_not, "company_description_pattern_not")
    if inc:
        payload["company_description_pattern_or"] = inc
    if exc:
        payload["company_description_pattern_not"] = exc
    if company_description_pattern_accent_insensitive is not None:
        payload["company_description_pattern_accent_insensitive"] = bool(
            company_description_pattern_accent_insensitive)


def _merge_extra(payload: dict, extra: Optional[dict]) -> dict:
    """`extra` = raw TheirStack DSL keys, merged LAST (they win
    over the typed arguments — it is the escape hatch to the ~110 vendor filters)."""
    if extra is None:
        return payload
    if not isinstance(extra, dict):
        raise _bad("`extra` must be a dict of TheirStack filters (vendor DSL).")
    payload.update(extra)
    return payload


def _project(result: Any, fields: tuple, full: bool) -> Any:
    """`full=True` → payload UNCHANGED; otherwise each item of `data` is narrowed to
    `fields`. The `metadata` envelope (total, truncated_*) is kept in every case."""
    if full:
        return result
    return output_projection.project(result, items_path="data", fields=fields)


#: The published rate card (OpenAPI spec, 17/08/2026), in API credits per record returned.
_CREDITS_PAR_OFFRE = 1
_CREDITS_PAR_ENTREPRISE = 3


def _with_credit_estimate(result: Any, par_record: int, unite: str) -> Any:
    """Add `credits_estimes` to the envelope (oto#174).

    TheirStack returns NO credit counter — neither in `metadata` nor in a
    header; only a separate balance call gives it. Procedures nonetheless said
    "count the credits from `metadata`": impossible, and the caller
    went over budget without knowing it. The backend knows the rate card and the number
    of records returned (that is already the metering, `_trace_quantity`): we say so, labelling
    it ESTIMATED — it is not a statement from the provider."""
    if not (isinstance(result, dict) and isinstance(result.get("data"), list)):
        return result
    out = dict(result)
    out["credits_estimes"] = par_record * len(result["data"])
    out["credits_estimes_source"] = (
        f"Estimated from the published rate card ({par_record} credit(s) per {unite} "
        "returned), not a counter: TheirStack returns none. The real balance "
        "is read on the TheirStack dashboard (API: "
        "GET /v0/billing/credit-balance).")
    return out


def _trace_quantity(result: Any) -> None:
    """Per-unit metering (partner billing, 21/08) — the number of records RETURNED
    in `data`, before projection (`_project` never changes the length of
    the list, only the keys of each item). This is what TheirStack
    actually bills: 1 API credit/job on jobs/search, 3/company on
    companies/search — see the module docstring. Both tools resolve
    to the SAME connector (`namespace_of` = first token, "theirstack" for
    both: no multi-token prefix "theirstack_jobs"/"theirstack_companies"
    is declared in the registry) — so it is the price grid of the partner's
    billing consumer (external repo) that must tell the two
    RATES apart by TOOL name, not by connector."""
    if isinstance(result, dict) and isinstance(result.get("data"), list):
        session_org.note_call_trace(quantity=len(result["data"]))


def _poser_units(result, is_platform: bool) -> None:
    """oto's internal quota when OUR key was the one used — noted as `units`, debited by
    the settlement of the call (`access.reglement`).

    Same two operations as `aiark`/`fullenrich`, and the same clean separation:
    - `units` counts ONLY platform mode — it is oto's quota on its own key,
      irrelevant when the customer brings their own;
    - `note_call_trace(quantity=…)` above is UNCONDITIONAL — it is the
      metering, and `tool_calls.key_mode` says separately which key the call
      went through, which the billing consumer reads to bill only
      the partner's key.
    Counted in RECORDS returned, not in calls: TheirStack bills us
    per record (1 credit/job, 3/company), so a call that returns 50
    jobs costs 50. An empty page debits 1 and a response without `data` nothing —
    the counter has always floored a debit at 1."""
    if not is_platform:
        return
    if isinstance(result, dict) and isinstance(result.get("data"), list):
        session_org.note_call_trace(units=max(1, len(result["data"])))
    else:
        session_org.note_call_trace(units=0)


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.theirstack.client import TheirStackClient

    connector_verify.register("theirstack", _verify, couvre=connector_verify.AUTH_QUOTA)

    def _client() -> tuple[TheirStackClient, bool]:
        key, is_platform = access.resolve_api_key("theirstack")
        return TheirStackClient(api_key=key), is_platform

    def _run(fn):
        """Translate a TheirStack refusal into an actionable tool error."""
        try:
            return fn()
        except ValueError as e:
            raise _bad(str(e))
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))

    @mcp.tool(annotations=LECTURE)
    def theirstack_jobs_search(
        company_names: Optional[list[str]] = None,
        posted_at_max_age_days: int = 90,
        job_country_code_or: Optional[list[str]] = None,
        employment_statuses_or: Optional[list[str]] = None,
        company_type: Optional[str] = None,
        company_description_pattern_or: Optional[list[str]] = None,
        company_description_pattern_not: Optional[list[str]] = None,
        company_description_pattern_accent_insensitive: Optional[bool] = None,
        limit: int = 25,
        page: int = 0,
        extra: Optional[dict] = None,
        full: bool = False,
    ) -> dict:
        """Job postings published by given companies (or by country / title / tech),
        from TheirStack — the "who is hiring what, where, since when" signal.

        Billing: credits are billed per company record returned — one company credit
        unlocks ALL the jobs + technologies + firmographics of that company (the API
        spec counts it as 1 API credit per job returned here; `limit` bounds the
        spend either way). Coverage is partial on small companies (~8% of small
        French wholesalers): an EMPTY `data` is a normal result, not an error — do
        not retry, move on.

        Returns `{metadata: {total_results?, truncated_results, truncated_companies,
        total_companies?}, data: [{company, job_title, date_posted, url, location}],
        credits_estimes, credits_estimes_source}` (`full=True` → the raw records
        instead). TheirStack returns NO credit counter (not in `metadata`, not in a
        header): `credits_estimes` is OUR estimate from the published rate (1 per
        job returned) — sum it to track a budget; the real balance is on the
        TheirStack dashboard.

        ⚠️ The company DOMAIN is NULLABLE (raw records, `full=True`): the same
        company can come back without it, from one day to the next. An exclusion or
        a dedup table keyed on the domain then lets that record through SILENTLY —
        key on the company name too, never on the domain alone.

        Industry and location filters take IDS (`industry_id_or`, `job_location_or`
        in `extra`), not names: resolve "Software" / "Paris" with `theirstack_catalog`
        first.

        Args:
            company_names: exact company names, CASE-SENSITIVE (`company_name_or`) —
                pass the name as TheirStack spells it. For looser matching put
                `company_name_case_insensitive_or` / `company_name_partial_match_or`
                / `company_domain_or` in `extra` instead.
            posted_at_max_age_days: only jobs posted in the last N days (default 90;
                0 = today only). TheirStack REQUIRES a date filter or a company
                identifier — this default satisfies it.
            job_country_code_or: ISO2 codes of the job location (e.g. ["FR"]).
            employment_statuses_or: any of full_time, part_time, temporary, internship,
                contract, freelance, co_founder, apprenticeship, seasonal, volunteer,
                other.
            company_type: "direct_employer" (drops recruiting agencies), "recruiting_agency"
                or "all".
            company_description_pattern_or: case-insensitive patterns, the hiring
                company's description must match ANY of them.
            company_description_pattern_not: patterns that EXCLUDE the company.
            company_description_pattern_accent_insensitive: True → "é" matches "e".
            limit: results per page (default 25) — this is the cost bound.
            page: 0-based page number.
            extra: any other TheirStack filter, merged LAST (overrides the typed args):
                `job_title_or` (keywords), `job_title_pattern_or` (regex),
                `job_technology_slug_or`, `company_technology_slug_or`,
                `company_country_code_or`, `min_employee_count`,
                `industry_id_or` / `industry_id_not` (integer ids),
                `job_location_or` / `job_location_not` (`[{"id": 2988507}]`, city or
                region ids), `job_seniority_or`, `workplace_types_or`,
                `include_total_results`… Industry and location NAMES are not accepted:
                get the ids with `theirstack_catalog` (kind="industries" / "locations").
                `order_by` is deprecated on jobs search: it is dropped (see `warnings`).
            full: return the raw TheirStack records (description, salary, hiring_team,
                company_object, technology_slugs…). Default: each item is projected to
                {company, job_title, date_posted, url, location}; the `metadata`
                envelope (total_results, truncated_results…) is always kept.
        """
        names = _clean_names(company_names, "company_names")
        if limit is not None and limit <= 0:
            raise _bad("`limit` must be ≥ 1.")
        if page is not None and page < 0:
            raise _bad("`page` is 0-based (≥ 0).")
        payload: dict = {"page": page, "limit": limit}
        if posted_at_max_age_days is not None:
            payload["posted_at_max_age_days"] = posted_at_max_age_days
        if names:
            payload["company_name_or"] = names
        if job_country_code_or:
            payload["job_country_code_or"] = list(job_country_code_or)
        statuses = _clean_names(employment_statuses_or, "employment_statuses_or")
        if statuses:
            payload["employment_statuses_or"] = _check_enum(
                statuses, _EMPLOYMENT_STATUSES, "employment_statuses_or")
        _common_filters(payload, company_type, company_description_pattern_or,
                        company_description_pattern_not,
                        company_description_pattern_accent_insensitive)
        payload = _merge_extra(payload, extra)
        warnings: list[str] = []
        if "order_by" in payload:
            payload.pop("order_by")
            warnings.append(_ORDER_BY_WARNING)
            log.warning("theirstack_jobs_search: deprecated `order_by` stripped from extra")
        client, is_platform = _client()
        result = _run(lambda: client.search_jobs(payload))
        _poser_units(result, is_platform)
        _trace_quantity(result)
        out = _with_credit_estimate(_project(result, _JOB_FIELDS, full),
                                    _CREDITS_PAR_OFFRE, "job")
        if warnings and isinstance(out, dict):
            out = {**out, "warnings": warnings}
        return out

    @mcp.tool(annotations=LECTURE)
    def theirstack_companies_search(
        company_names: Optional[list[str]] = None,
        company_country_code_or: Optional[list[str]] = None,
        company_type: Optional[str] = None,
        company_description_pattern_or: Optional[list[str]] = None,
        company_description_pattern_not: Optional[list[str]] = None,
        company_description_pattern_accent_insensitive: Optional[bool] = None,
        limit: int = 25,
        page: int = 0,
        extra: Optional[dict] = None,
        full: bool = False,
    ) -> dict:
        """Company records from TheirStack — firmographics + the technologies detected
        in their job postings (ERP, CRM, e-commerce stack…): the technographic read
        on a named company or a filtered segment.

        Billing: credits are billed per company record returned — one company credit
        unlocks ALL the jobs + technologies + firmographics of that company (the API
        spec counts 3 API credits per company returned here; `limit` bounds the
        spend). Coverage is partial on small companies (~8% of small French
        wholesalers): an EMPTY `data` is a normal result, not an error — do not
        retry, move on. `metadata.truncated_companies` > 0 means the credit balance,
        not the filter, cut the list.

        Returns `{metadata: {…, truncated_companies, total_companies?}, data: [{name,
        domain, employee_count, industry, technology_names}], credits_estimes,
        credits_estimes_source}` (`full=True` → the raw records instead).
        TheirStack returns NO credit counter (not in `metadata`, not in a header):
        `credits_estimes` is OUR estimate from the published rate (3 per company
        returned) — sum it to track a budget; the real balance is on the
        TheirStack dashboard.

        Industry filters take IDS (`industry_id_or` / `industry_id_not` in `extra`), not
        names: resolve "Software" with `theirstack_catalog(kind="industries")` first.

        Args:
            company_names: exact company names, CASE-SENSITIVE (`company_name_or`).
                For looser matching put `company_name_case_insensitive_or` /
                `company_name_partial_match_or` / `company_domain_or` in `extra`.
            company_country_code_or: ISO2 codes of the HQ country (e.g. ["FR"]).
            company_type: "direct_employer" (drops recruiting agencies), "recruiting_agency"
                or "all".
            company_description_pattern_or: case-insensitive patterns, the company
                description must match ANY of them (e.g. ["grossiste", "distributeur"]).
            company_description_pattern_not: patterns that EXCLUDE the company.
            company_description_pattern_accent_insensitive: True → "é" matches "e".
            limit: results per page (default 25) — the cost bound.
            page: 0-based page number.
            extra: any other TheirStack filter, merged LAST (overrides the typed args):
                `company_technology_slug_or` (companies using a tech),
                `min_employee_count` / `max_employee_count`,
                `industry_id_or` / `industry_id_not` (integer ids — get them from
                `theirstack_catalog(kind="industries", query=…)`, names are not accepted),
                `company_name_partial_match_or`, `job_filters` + `min_num_jobs_found`
                (hiring signals), `expand_technology_slugs`, `order_by`,
                `include_total_results`…
            full: return the raw records (technology_slugs, jobs_found,
                technologies_found, linkedin_url, revenue, funding…). Default: each
                item is projected to {name, domain, employee_count, industry,
                technology_names}; the `metadata` envelope is always kept.
        """
        names = _clean_names(company_names, "company_names")
        if limit is not None and limit <= 0:
            raise _bad("`limit` must be ≥ 1.")
        if page is not None and page < 0:
            raise _bad("`page` is 0-based (≥ 0).")
        payload: dict = {"page": page, "limit": limit}
        if names:
            payload["company_name_or"] = names
        if company_country_code_or:
            payload["company_country_code_or"] = list(company_country_code_or)
        _common_filters(payload, company_type, company_description_pattern_or,
                        company_description_pattern_not,
                        company_description_pattern_accent_insensitive)
        payload = _merge_extra(payload, extra)
        client, is_platform = _client()
        result = _run(lambda: client.search_companies(payload))
        _poser_units(result, is_platform)
        _trace_quantity(result)
        return _with_credit_estimate(_project(result, _COMPANY_FIELDS, full),
                                     _CREDITS_PAR_ENTREPRISE, "company")

    @mcp.tool(annotations=LECTURE)
    def theirstack_catalog(
        kind: Literal["industries", "locations"],
        query: Optional[str] = None,
        country_code: Optional[str] = None,
        ids: Optional[list[int]] = None,
        limit: int = 10,
        page: int = 0,
        full: bool = False,
    ) -> dict:
        """Look up TheirStack ids by name, for the id-based search filters: turn
        "Software" into an `industry_id` and "Paris" into a location `id`. No record
        is bought, so oto bills nothing (industries: free per TheirStack's spec;
        locations: a catalog read, not a priced record).

        - kind="industries": `query` is matched (case-insensitive) against the industry
          name, hierarchy and description. Use the `industry_id` values in
          `industry_id_or` / `industry_id_not` (jobs and companies search, via `extra`).
        - kind="locations": `query` is a place name (city, region, country), optionally
          narrowed by `country_code` (ISO2) — or pass `ids` to read locations back. The
          best match comes first (ranked by job volume). Use the `id` values in
          `job_location_or` / `job_location_not` as `[{"id": n}]` (jobs search only).

        Returns `{kind, data: [...]}`: industries → `{industry_id, industry, hierarchy}`;
        locations → `{id, display_name, country_code, feature_code}`. `full=True` returns
        the raw records (industries + description, parent_id, companies, jobs;
        locations + name, admin1_name, country_name, feature_name).

        Args:
            kind: "industries" or "locations".
            query: name to search (empty → the first page of the catalog).
            country_code: locations only — ISO2 country filter (e.g. "FR").
            ids: locations only — read these location ids back.
            limit: results per page (default 10).
            page: 0-based page number.
            full: return the raw catalog records instead of the projected ones.
        """
        if kind not in ("industries", "locations"):
            raise _bad('`kind` must be "industries" or "locations".')
        if limit is None or limit <= 0:
            raise _bad("`limit` must be ≥ 1.")
        if page is None or page < 0:
            raise _bad("`page` is 0-based (≥ 0).")
        q = query.strip() if isinstance(query, str) else None
        client, is_platform = _client()
        if kind == "industries":
            if country_code or ids:
                raise _bad("`country_code` / `ids` only apply to kind=\"locations\".")
            raw = _run(lambda: client.list_industries(industry=q or None, page=page,
                                                      limit=limit))
            data = raw.get("data", []) if isinstance(raw, dict) else raw
        else:
            raw = _run(lambda: client.list_locations(
                name=q or None, ids=list(ids) if ids else None,
                country_code=(country_code or "").strip().upper() or None,
                offset=page * limit, limit=limit))
            data = raw if isinstance(raw, list) else (raw or {}).get("data", [])
        # Free lookup: the metering says so explicitly (no `units` on our key, no
        # `quantity` for the partner grid), rather than leaving the settlement to guess.
        if is_platform:
            session_org.note_call_trace(quantity=0, units=0)
        else:
            session_org.note_call_trace(quantity=0)
        return _project({"kind": kind, "data": data or []}, _CATALOG_FIELDS[kind], full)
