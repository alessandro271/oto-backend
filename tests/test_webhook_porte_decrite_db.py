"""La porte d'un webhook décrite par des paramètres, EN BASE — ce qu'une doublure ne
peut pas prouver.

`tests/test_webhook_hmac_generique.py` double les trois lectures/écritures neuves de
`db/runner_triggers.py` ; leurs gardes vivent pourtant dans le SQL et nulle part
ailleurs :

1. **`trigger_en_installation`** : les quatre gardes du `WHERE` — préréglage parmi
   ceux dont le secret vient de la source, AUCUN secret collé, une adresse PRIVÉE, une
   fenêtre qui court encore à l'horloge de la base.
2. **`trigger_hmac`** : trouvé par son id ET un préréglage du schéma `hmac`, avec son
   secret chiffré et sa configuration.
3. **`poser_config_de_hook`** : la configuration se pose, se relit en objet, se
   retire (`None` ou `{}`), et seulement dans l'org de l'agent.
"""
from __future__ import annotations

import datetime

import pytest

ORG, AUTRE_ORG = 8240, 8241
MODES = ("standard_webhooks", "hmac", "stripe", "minari")
CHIFFRE = "enveloppe-chiffree-factice"


@pytest.fixture(scope="module")
def db(live):
    from oto_mcp import db as module
    return module


def _fenetre(minutes: int) -> dict:
    fin = (datetime.datetime.now(datetime.timezone.utc)
           + datetime.timedelta(minutes=minutes))
    return {"setup_until": fin.isoformat()}


def _webhook(db, *, org=ORG, hook_auth="stripe", secret_enc=None, slug="h_privee",
             config=None) -> int:
    t = db.create_trigger(org, "proprietaire", procedure="veille", tz="UTC", tools=["a"],
                          kind="webhook", model="claude-sonnet-5")
    tid = t["id"]
    assert db.poser_auth_de_hook(tid, org, hook_auth, secret_enc=secret_enc)
    if slug:
        # Une adresse propre à chaque agent : la colonne est unique.
        assert db.poser_adresse_de_hook(tid, org, f"{slug}_{tid}")
    if config is not None:
        assert db.poser_config_de_hook(tid, org, config)
    return tid


# ── 1. la fenêtre d'installation ─────────────────────────────────────────────

def test_en_fenetre_sans_secret_avec_adresse_l_agent_est_trouve(db):
    tid = _webhook(db, config=_fenetre(10))
    t = db.trigger_en_installation(tid, MODES)
    assert t and t["id"] == tid and t["org_id"] == ORG
    assert t["hook_auth_config"]["setup_until"]
    # Le secret chiffré ne sort pas par cette lecture : elle n'en a pas besoin.
    assert "hook_signing_secret_enc" not in t


def test_fenetre_EXPIREE_rien(db):
    tid = _webhook(db, config=_fenetre(-1))
    assert db.trigger_en_installation(tid, MODES) is None


def test_sans_fenetre_rien(db):
    tid = _webhook(db)
    assert db.trigger_en_installation(tid, MODES) is None
    tid = _webhook(db, config={"params": {"header": "x-sig"}})
    assert db.trigger_en_installation(tid, MODES) is None


def test_un_secret_DEJA_POSE_ferme_la_fenetre(db):
    tid = _webhook(db, secret_enc=CHIFFRE, config=_fenetre(10))
    assert db.trigger_en_installation(tid, MODES) is None


def test_un_AUTRE_mode_n_ouvre_pas_la_fenetre(db):
    tid = _webhook(db, hook_auth="bearer", config=_fenetre(10))
    assert db.trigger_en_installation(tid, MODES) is None
    tid = _webhook(db, hook_auth="none", config=_fenetre(10))
    assert db.trigger_en_installation(tid, MODES) is None
    # Le mode de l'agent, absent de ceux que la route demande.
    tid = _webhook(db, hook_auth="shopify", config=_fenetre(10))
    assert db.trigger_en_installation(tid, MODES) is None


def test_SANS_adresse_privee_la_fenetre_ne_s_ouvre_jamais(db):
    tid = _webhook(db, slug=None, config=_fenetre(10))
    assert db.trigger_en_installation(tid, MODES) is None


def test_la_fenetre_d_une_org_ne_s_ouvre_pas_par_l_id_d_une_autre(db):
    ouverte = _webhook(db, org=AUTRE_ORG, config=_fenetre(10))
    fermee = _webhook(db, org=ORG)
    assert db.trigger_en_installation(fermee, MODES) is None
    t = db.trigger_en_installation(ouverte, MODES)
    assert t and t["id"] == ouverte and t["org_id"] == AUTRE_ORG


# ── 2. l'agent du schéma `hmac` ─────────────────────────────────────────────

def test_trigger_hmac_rend_le_secret_chiffre_et_la_configuration(db):
    params = {"params": {"header": "x-my-signature", "prefix": "sha256="}}
    tid = _webhook(db, hook_auth="hmac", secret_enc=CHIFFRE, config=params)
    t = db.trigger_hmac(tid, ("hmac", "stripe"))
    assert t and t["id"] == tid
    assert t["hook_signing_secret_enc"] == CHIFFRE
    assert t["hook_auth_config"] == params


def test_trigger_hmac_un_AUTRE_mode_rien(db):
    tid = _webhook(db, hook_auth="standard_webhooks", secret_enc=CHIFFRE)
    assert db.trigger_hmac(tid, ("hmac", "stripe")) is None
    tid = _webhook(db, hook_auth="shopify", secret_enc=CHIFFRE)
    assert db.trigger_hmac(tid, ("hmac", "stripe")) is None


def test_trigger_hmac_id_inconnu_rien(db):
    assert db.trigger_hmac(987654321, ("hmac", "stripe")) is None


# ── 3. la pose de la configuration ──────────────────────────────────────────

def test_poser_relire_retirer_la_configuration(db):
    tid = _webhook(db, hook_auth="static_header")
    config = {"params": {"header": "x-api-key"}}
    assert db.poser_config_de_hook(tid, ORG, config)
    assert db.get_trigger(tid, ORG)["hook_auth_config"] == config
    assert db.poser_config_de_hook(tid, ORG, {})
    assert db.get_trigger(tid, ORG)["hook_auth_config"] is None
    assert db.poser_config_de_hook(tid, ORG, config)
    assert db.poser_config_de_hook(tid, ORG, None)
    assert db.get_trigger(tid, ORG)["hook_auth_config"] is None


def test_poser_la_configuration_depuis_une_AUTRE_org_ne_touche_rien(db):
    config = {"params": {"header": "x-api-key"}}
    tid = _webhook(db, hook_auth="static_header", config=config)
    voisin = _webhook(db, org=AUTRE_ORG, hook_auth="static_header", config=config)
    assert db.poser_config_de_hook(tid, AUTRE_ORG, _fenetre(10)) is False
    assert db.get_trigger(tid, ORG)["hook_auth_config"] == config
    assert db.get_trigger(voisin, AUTRE_ORG)["hook_auth_config"] == config
    assert db.poser_config_de_hook(tid, ORG, None)
    assert db.get_trigger(voisin, AUTRE_ORG)["hook_auth_config"] == config


def test_brancher_la_source_efface_la_configuration(db):
    """Une source branchée par le serveur ne lit ni paramètres ni fenêtre : ceux d'un
    mode précédent ne survivent pas."""
    tid = _webhook(db, hook_auth="hmac", config={"params": {"header": "x-sig"}})
    assert db.brancher_la_source(tid, ORG, hook_auth="bearer", hook_slug=f"h_br_{tid}",
                                 secret_hash="haché", sources=[{"id": "s"}],
                                 sources_avant=None)
    assert db.get_trigger(tid, ORG)["hook_auth_config"] is None
