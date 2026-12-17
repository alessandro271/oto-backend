## prerequisite — a pharow api key

in Pharow, open **Integrations → API** and click **Generate my API key**, then paste it into oto: it is shown only once. Reference: [Pharow API](https://docs.pharow.com).
- the API is included in **every Pharow plan**, the trial included; a paused or ended subscription, or a trial over, makes the key answer 401
- your own key only: no shared oto key — the calls spend **your Pharow credits**
- the "test connection" button reads the credit balance: free, no side effect

## usage — companies, decision makers, emails and phones

`pharow` reads for free, `pharow_act` spends credits; each call names its function in `op`.

- "how many Pharow credits are left" → `pharow(op="get_credits")`
- "find this company" → `pharow_act(op="lookup_company", company_siren="552100554")` (or `company_url`, `company_linkedin_url`, `company_name` with `per_page` for several matches): gives its `pharow_company_id` and `company_nb_available_positions_pharow`
- "the sales directors there" → `pharow_act(op="search_positions_in_company", pharow_company_id="…", seniority="director", department="sales")`; `include_keyword="ingénieur devops"` filters on the job title
- "find this person" → `pharow_act(op="lookup_position", person_linkedin_url="https://www.linkedin.com/in/…")`, or `person_first_name` + `person_last_name` with a company identifier
- "their emails and phones" → `pharow_act(op="start_position_enrichment", items=[{"pharow_people_id": "…", "pharow_company_id": "…"}], search_email=true, verify_email=true)` (add `search_phone=true` for the mobile), then `pharow(op="get_position_enrichment", enrichment_uuid="…")` until `status` is `completed`
- "the full company profile" → `pharow_act(op="start_company_enrichment", items=[{"pharow_company_id": "…"}])`, then `pharow(op="get_company_enrichment", enrichment_uuid="…")`

## note — credits, batches and pages

- ⚠️ **every lookup, search and enrichment spends Pharow credits**: lookups 0.1 per result, search inside a company 0.5 per result, company enrichment 1 per company, person enrichment 1 per person **+0.2 per email found, +5 per mobile phone found**. Nothing is charged for a record already in one of your Pharow lists, nor for an email or phone not found. Each answer gives the credits consumed and left in `meta.credits`. A start reserves its worst case first (10 people with `search_phone` ≈ 62 credits): when the balance does not cover it, the start is refused — send fewer items or skip `search_phone`
- **enrichments run in two steps**: the start answers an `enrichment_uuid`; its results answer `status: "pending"` with `retry_after_seconds` until the batch is done — wait that delay, then read again. 10 companies or people per batch at most
- enriched records also land in a monthly list of your Pharow app ("YYYY-MM - API Company Enrich", "YYYY-MM - API Position Enrich")
- **pages**: `per_page` (50 at most, each result charged) and `page` (20 at most); `meta.pagination.total_pages` says how many there are
- rate limit: **5 requests per second, 60 per minute** for the whole account (429 above); oto paces calls at 4 every 5 seconds; after a 429, wait about a minute
- not served: a search of companies by criteria (sector, region, size) — the API has none; it is done in the Pharow app
