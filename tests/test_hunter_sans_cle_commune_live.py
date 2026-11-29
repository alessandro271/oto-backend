"""Hunter n'a plus de clé commune : chaque compte connecte la sienne (29/11/2026).

Ce que ce banc tient, sur une vraie base et par le résolveur réel
(`resolve._resolve_credential_impl`) :
1. le registre ne déclare plus le mode `platform` pour `hunter`, ni de palier gratuit ;
2. une ligne plateforme Hunter restée au coffre, OUVERTE et même accordée à l'org, ne
   sert plus personne — le walker l'ignore (gate `auth_modes`) ;
3. le refus dit de poser sa clé, avec le lien de la carte du connecteur, et ne propose
   jamais de prêt d'une clé plateforme ;
4. témoin : la même ligne sur un connecteur qui garde le mode `platform` est servie —
   c'est bien le registre qui coupe, pas l'absence de ligne ;
5. une clé personnelle, d'équipe ou d'org continue de servir.
"""
from __future__ import annotations

import os

import pytest

from _base_jetable import base_jetable
from oto_mcp.mcp_errors import McpError

ORG = 42
SUB = "membre-hunter"


@pytest.fixture
def base(pg_dsn, monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", os.urandom(32).hex())
    with base_jetable(pg_dsn):
        from oto_mcp.db import init_db
        init_db()
        yield


@pytest.fixture
def membre_de_l_org(monkeypatch):
    from oto_mcp import access

    monkeypatch.setattr(access, "current_org", lambda sub: ORG)


def _resoudre(provider: str):
    from oto_mcp.access import resolve

    return resolve._resolve_credential_impl(provider, "auto", SUB, check_usage=False)


def _cle_plateforme_ouverte_et_accordee(provider: str) -> None:
    """La ligne telle qu'une ancienne pose l'a laissée : ouverte ET accordée à l'org.

    Écrite EN BRUT : le coffre refuse désormais de poser une clé plateforme `hunter`
    (`providers.require_credential`), mais une ligne posée avant reste en base."""
    from psycopg.types.json import Jsonb

    from oto_mcp import credentials_store, crypto
    from oto_mcp.db._conn import _connect

    aad = credentials_store._aad(credentials_store.PLATFORM, "env", provider, "")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO connector_credentials (entity_type, entity_id, connector, account, "
            "secret_enc, share_mode, share_down) VALUES (%s, 'env', %s, '', %s, 'open', %s)",
            (credentials_store.PLATFORM, provider, crypto.encrypt("cle-commune", aad),
             Jsonb([f"org:{ORG}"])))


def test_le_coffre_refuse_de_poser_une_cle_plateforme_hunter(base):
    from oto_mcp import credentials_store

    with pytest.raises(ValueError, match="does not accept a platform credential"):
        credentials_store.set_credential(credentials_store.PLATFORM, "env", "hunter",
                                         "cle-commune", set_by="system")


def test_le_registre_ne_declare_plus_de_cle_commune_hunter():
    from oto_mcp import providers

    c = providers.REGISTRY["hunter"]
    assert "platform" not in c.auth_modes
    assert c.auth_modes == {"byo_user", "byo_org"}
    assert c.platform_key_open is False and c.default_quota == 0
    assert "hunter" not in providers.QUOTA_DEFAULTS
    carte, = [x for x in providers.public_catalog() if x["name"] == "hunter"]
    assert carte["free_tier"] is None


def test_une_ligne_plateforme_restee_au_coffre_ne_sert_plus(base, membre_de_l_org):
    from oto_mcp import credentials_store, links

    _cle_plateforme_ouverte_et_accordee("hunter")
    assert credentials_store.list_platform_instances("hunter"), "la ligne est bien là"

    with pytest.raises(McpError) as e:
        _resoudre("hunter")
    msg = str(e.value)
    assert "No `hunter` key configured for you" in msg, msg
    assert "Set your own key" in msg, msg
    assert "oto does not provide a `hunter` platform key" in msg, msg
    assert "lend" not in msg and "oto's admins" not in msg, msg
    lien = links.ou_poser_la_cle(SUB, org=ORG, connecteur="hunter")
    assert lien, "l'instance de test déclare une page des connecteurs"
    assert lien in msg, msg


def test_temoin_un_connecteur_a_cle_commune_la_sert_toujours(base, membre_de_l_org):
    _cle_plateforme_ouverte_et_accordee("serper")
    servi = _resoudre("serper")
    assert servi.is_platform and servi.secret == "cle-commune"


def test_la_cle_du_membre_sert_toujours(base, membre_de_l_org):
    from oto_mcp import credentials_store

    _cle_plateforme_ouverte_et_accordee("hunter")
    credentials_store.set_credential("member", f"{ORG}:{SUB}", "hunter", "cle-perso",
                                     set_by=SUB)
    servi = _resoudre("hunter")
    assert not servi.is_platform and servi.secret == "cle-perso"


def test_la_cle_de_l_org_sert_toujours(base, membre_de_l_org):
    from oto_mcp import credentials_store

    credentials_store.set_credential("org", str(ORG), "hunter", "cle-org", set_by=SUB)
    servi = _resoudre("hunter")
    assert servi.mode == "org" and servi.secret == "cle-org"


def test_le_refus_ne_lit_pas_le_coffre_pour_proposer_un_pret(monkeypatch):
    """Le gate du registre décide avant toute lecture : une ligne plateforme présente ne
    fait pas proposer un prêt qui ne servirait à rien."""
    from oto_mcp.access import indices

    def _interdit(p):  # pragma: no cover - ne doit jamais être appelé
        raise AssertionError("le coffre plateforme a été lu pour hunter")

    monkeypatch.setattr(indices.links, "ou_poser_la_cle", lambda *a, **k: " (carte)")
    monkeypatch.setattr(indices.credentials_store, "list_platform_instances", _interdit)
    assert indices._poser_ou_accorder("sub", ORG, "hunter") == (
        "Set your own key (carte) — oto does not provide a `hunter` platform key.")
