## prerequisite — supabase api key (pat)

create a personal access token (`sbp_…`) in [Supabase](https://supabase.com) (Account → Access Tokens), then paste it into oto.
- it is a **Management API** token (not a project key)

## usage — management api: projects, auth, logs

drive your Supabase projects via the Management API: list, auth config, log queries.
- "list my Supabase projects"
- "show the auth config of project `abcd…` (site_url, redirect allow-list, providers)"
- "pull the latest `auth_logs` of the project"
- "query the `postgres_logs` over the last 2 hours"

## usage — row writes with `supabase_act` (access level `full`)

off by default: an org admin sets the Supabase access level to `full`, then lists in the Supabase connection the **projects open to writes** (none listed, none open) and, besides `public`, the **schemas open to writes** (Supabase's own schemas — auth, storage… — never). writes run on the project's Postgres as its privileged role (Row Level Security does not apply), each one confirmed. rows only, through four ops: the tool builds the SQL itself and takes none.
- "insert these 3 rows into `public.leads` of project `abcd…`" (`insert_rows`; `upsert_rows` with `on_conflict`)
- "set `status = 'won'` on the row where `id = 42`" (`update_rows`, `where` required)
- "delete the leads where `status` is `lost` and `updated_at < 2026-01-01`" (`delete_rows`, `where` required — never a whole table)
- `where` is a list of conditions, all of which must hold: `=`, `<>`, `<`, `<=`, `>`, `>=`, `in`, `is null`, `is not null`
- prepare with `dry_run=true`: the SQL it would run, and for update/delete how many rows match today
- free SQL writes are not offered: for schema changes, migrations or SQL of your own, use the official Supabase MCP server
