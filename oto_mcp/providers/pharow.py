"""Registry declaration of the `pharow` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# pharow: the French B2B prospecting database — find a company by SIREN, website,
# LinkedIn page or name, list the people in post inside it, find a person, enrich
# companies and people (professional email, mobile phone) in batches of ten, read the
# credit balance. A neighbour of `theirstack`, `kaspr` and `fullenrich` by trade. Served
# by the GENERIC READER of its description (`tools/decrits.py`): no `tools/pharow.py`,
# the library's engine runs the description (auth `bearer`). Label, namespace, modes and
# the credential field are read in the description: `byo_user` and `byo_org`, no
# platform key (the calls spend the customer's own Pharow credits). The key is kept under
# `key`, resolved by `access.resolve_api_key`.
#
# The pair splits on the description's classes: `pharow` reads for free (balance, results
# of an enrichment), `pharow_act` holds every call that spends Pharow credits (lookups,
# search inside a company, enrichment starts). An enrichment is two calls: its start
# answers an `enrichment_uuid`, its results are read by that uuid (`status: pending`
# until the batch is done) — the reader does not serve `async`, so the agent chains them.
# The probe reads the balance (healthy from 0.1 credit, one lookup result). A 402 on
# an enrichment start is its reservation over the balance: named, marks nothing.
CONNECTOR = _decrit(
    "pharow",
    help="French B2B prospecting database: companies by SIREN or website, the people in "
         "post inside them, professional emails and mobile phones",
    href="https://pharow.com",
    key_help="Pharow → Integrations → API section → Generate my API key, then copy it: it is "
             "shown only once. The API is included in every Pharow plan, trial included; "
             "searches and enrichments spend the account's Pharow credits.",
)

CATEGORY = "Lead & company data"
PUBLISHER = "Pharow"
LOGO_DOMAIN = "pharow.com"

DESCRIPTION = (
    "Pharow, the French B2B prospecting database: find a company by SIREN, website, "
    "LinkedIn page or name; list the people in post inside it by seniority, department "
    "or job title; find a person by LinkedIn profile or by name and company; enrich "
    "companies and people with their professional email and mobile phone. Your own "
    "Pharow API key and credits."
)
