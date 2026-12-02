CREATE TABLE IF NOT EXISTS partages_d_agents_rabattus (
id BIGSERIAL PRIMARY KEY,
agent_id TEXT NOT NULL,
org_id BIGINT NOT NULL,
role_avant TEXT NOT NULL,
permission_avant TEXT NOT NULL,
marque TEXT NOT NULL,
rabattu_le TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_partages_d_agents_rabattus_org
ON partages_d_agents_rabattus (org_id, agent_id);
