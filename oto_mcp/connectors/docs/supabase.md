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

off by default: an org admin sets the Supabase access level to `full`, then lists in the Supabase connection the **projects open to writes** (none listed, none open) and, besides `public`, the **schemas open to writes** (Supabase's own schemas — auth, storage… — never). writes run on the project's Postgres as its privileged role (Row Level Security does not apply), each one confirmed. rows only: the structure and the rights of the database (tables, columns, roles, grants, settings) stay out of reach.
- "insert these 3 rows into `public.leads` of project `abcd…`" (`insert_rows`; `upsert_rows` with `on_conflict`)
- "set `status = 'won'` on the row where `id = 42`" (`update_rows`, `match` required)
- "delete the rows where `email = …`" (`delete_rows`, `match` required — never a whole table)
- "mark as `lost` the leads of `public.leads` untouched for 90 days" (`execute_sql`: one SELECT, INSERT, UPDATE or DELETE on schema-qualified tables; UPDATE/DELETE without WHERE, a CTE that writes and SELECT INTO refused)
- prepare with `dry_run=true`: the SQL it would run, and for update/delete how many rows match today
