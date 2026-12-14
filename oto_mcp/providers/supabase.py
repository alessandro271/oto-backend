"""Registry declaration of the `supabase` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

CONNECTOR = _c(
    "supabase", ["supabase"], auth_modes={"byo_user"}, keyed=True,
    secret_kind="api_key", label="Supabase",
    help="Management API (projets, config auth, logs) ; écritures SQL au niveau `full`",
    href="https://supabase.com", modules=("supabase", "supabase_act"),
)

CATEGORY = "Product & data"
PUBLISHER = "Supabase"
LOGO_DOMAIN = "supabase.com"

DESCRIPTION = (
    "The Supabase Management API: list projects, read the authentication "
    "configuration and the logs. At the `full` access level, an admin opens the "
    "writes on a project's Postgres database: insert, upsert, update and delete "
    "rows (always filtered), or run one SQL statement — as the project's "
    "privileged role, Row Level Security does not apply."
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
                                               "delete_rows", "execute_sql")},
    },
}
