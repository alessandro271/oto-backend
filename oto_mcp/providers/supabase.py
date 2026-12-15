"""Registry declaration of the `supabase` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import CredentialField, _c

# ONE secret, the Management API PAT, and two NON-secret fields that bound the writes of
# `supabase_act` (decided 15/12/2026), set with the token by the member who sets it
# (`byo_user`), kept in `meta` (`in_meta`): a PAT already set stays
# a raw key in the vault, the reads resolve it as before (`resolve_api_key`).
# - `projects`: a PAT reaches EVERY project of its owner, so the writes only reach the
#   projects listed here — none listed, none open. The reads are not bounded by it.
# - `schemas`: `public` is always open; a schema of the org's own is opened here.
#   Supabase's and Postgres's own schemas cannot be (`tools/supabase_act.py`).
CONNECTOR = _c(
    "supabase", ["supabase"], auth_modes={"byo_user"}, keyed=True,
    secret_kind="api_key", label="Supabase",
    help="Management API (projets, config auth, logs) ; écritures de lignes au niveau `full`",
    href="https://supabase.com", modules=("supabase", "supabase_act"),
    # A Postgres error quotes the value it refused: the call log and Sentry keep the
    # code of a `supabase_*` tool's error, never its message (`lectures_sensibles`).
    erreurs_tues=True,
    credential_fields=(
        CredentialField(
            "key", "Access token", secret=True,
            help="Personal access token (sbp_…): Supabase → Account → Access Tokens."),
        CredentialField(
            "projects", "Projects open to writes", secret=False, required=False,
            in_meta=True,
            help="Refs of the projects whose rows may be written (access level `full`), "
                 "separated by commas. Empty: no project is open to writes. The reads "
                 "are not affected."),
        CredentialField(
            "schemas", "Schemas open to writes", secret=False, required=False,
            in_meta=True,
            help="`public` is always open. Other schemas of your own, separated by "
                 "commas. Supabase's own schemas (auth, storage…) cannot be opened."),
    ),
)

CATEGORY = "Product & data"
PUBLISHER = "Supabase"
LOGO_DOMAIN = "supabase.com"

DESCRIPTION = (
    "The Supabase Management API: list projects, read the authentication "
    "configuration and the logs. At the `full` access level, an admin opens the "
    "writes on the rows of a project's Postgres database: insert, upsert, update "
    "and delete rows, update and delete always through a structured filter and "
    "capped in rows touched. The `full` level also reads the open schemas. No "
    "free SQL writes and never the structure or the rights of the database: the "
    "official Supabase MCP server covers that. Only the projects and schemas the "
    "connection opens; as the project's privileged role, Row Level Security does "
    "not apply."
)

# Access levels (`connectors/access_levels.py`). A Supabase PAT has no scopes: it reaches
# whatever its owner reaches. The two "scopes" below are ours and only split reading from
# writing: `read` serves the three reads and leaves `supabase_act` out of the toolbox;
# `full` serves the writes too. `read` is the DEFAULT, so a PAT installed while the
# connector only read keeps reading until an org admin opens `full` — no consent to replay.
_READ = ("supabase:read",)
_WRITE = ("supabase:write",)
ACCESS_LEVELS = {
    "levels": {"read": _READ, "full": _READ + _WRITE},
    "default": "read",
    "widening_needs_consent": False,
    "tools": {
        "supabase_list_projects": _READ,
        "supabase_auth_config": _READ,
        "supabase_query_logs": _READ,
        "supabase_act": {op: _WRITE for op in ("insert_rows", "upsert_rows", "update_rows",
                                               "delete_rows")},
    },
}
