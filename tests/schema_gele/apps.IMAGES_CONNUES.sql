CREATE TABLE IF NOT EXISTS images_connues (
empreinte TEXT PRIMARY KEY,
url TEXT NOT NULL,
origine TEXT NOT NULL CHECK (origine IN ('app', 'ligne')),
etat TEXT NOT NULL DEFAULT 'a_copier' CHECK (etat IN ('a_copier', 'copiee', 'refusee')),
essais INT NOT NULL DEFAULT 0,
detail TEXT,
octets INT,
type_image TEXT,
appris_le TIMESTAMPTZ NOT NULL DEFAULT NOW(),
prochain_essai TIMESTAMPTZ NOT NULL DEFAULT NOW(),
reservee_jusqu_a TIMESTAMPTZ,
copiee_le TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS images_connues_a_copier_idx
ON images_connues (prochain_essai) WHERE etat = 'a_copier';
CREATE TABLE IF NOT EXISTS images_connues_orgs (
empreinte TEXT NOT NULL REFERENCES images_connues(empreinte) ON DELETE CASCADE,
org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
appris_le TIMESTAMPTZ NOT NULL DEFAULT NOW(),
PRIMARY KEY (empreinte, org_id)
);
CREATE INDEX IF NOT EXISTS images_connues_orgs_org_idx ON images_connues_orgs (org_id);
