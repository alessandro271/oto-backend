"""Slack — QUI lit peut se nommer (`author`), comme qui écrit.

Une lecture passe par l'app par défaut (canal → app, DM → personne). Or l'app ne voit
pas un canal privé ni un DM où elle n'est pas : Slack lui répond `channel_not_found`,
et aucune API ne la fait entrer dans un canal privé. La personne, elle, y est souvent :
`author="me"` lit avec SON jeton, sans inviter l'app. Absent, rien ne change.

Et la réponse d'un envoi dit OÙ il est arrivé en relisant le canal avec la MÊME
identité que l'envoi : relu par l'app, un message posté en `author="me"` dans un
canal privé revenait `_channel: {"unknown": "channel_not_found"}`.
"""
import asyncio
from unittest.mock import patch

import pytest

from oto.tools.slack.client import SlackError

from oto_mcp import error_taxonomy
from oto_mcp.mcp_errors import McpError

from oto_mcp.tools import slack as slack_tools


# --- la règle, seule ----------------------------------------------------------

@pytest.mark.parametrize("bot,user,author,attendu", [
    (True, True, None, None),      # absent : le routage du client, inchangé
    (True, False, None, None),
    (True, True, "me", True),
    (True, True, "app", False),
    (False, True, "me", True),
    (True, False, "app", False),
])
def test_un_lecteur_nomme_est_tenu_absent_laisse_le_routage(bot, user, author, attendu):
    assert slack_tools._lecteur(bot, user, author) is attendu


@pytest.mark.parametrize("bot,user,author,manque", [
    (True, False, "me", "xoxp-"),
    (False, True, "app", "xoxb-"),
])
def test_un_lecteur_sans_son_jeton_est_refuse_jamais_remplace(bot, user, author, manque):
    with pytest.raises(McpError) as e:
        slack_tools._lecteur(bot, user, author)
    assert manque in str(e.value)
    assert error_taxonomy.classify(e.value).code == "invalid_input"


def test_une_connexion_partagee_ne_lit_jamais_en_moi():
    """Le jeton utilisateur d'une connexion d'org est celui de qui a installé :
    lire « en moi » lirait SES canaux privés et SES DM."""
    with pytest.raises(McpError) as e:
        slack_tools._lecteur(True, False, "me", partage=True)
    assert "organisation" in str(e.value)
    assert slack_tools._lecteur(True, False, None, partage=True) is None


# --- sur l'outil monté --------------------------------------------------------

def _monte(monkeypatch, bot, user):
    class _RC:
        fields = {"bot_token": bot, "user_token": user}
        key = None
        is_platform = False
    monkeypatch.setattr(slack_tools.access, "resolve_credential", lambda *a, **k: _RC())
    from fastmcp import FastMCP
    patcher = patch("oto.tools.slack.client.SlackClient")
    cls = patcher.start()
    m = FastMCP("t")
    slack_tools.register(m)
    return m, cls, patcher


def _fn(m, name):
    return asyncio.run(m.get_tool(name)).fn


@pytest.mark.parametrize("author,as_user", [(None, None), ("me", True), ("app", False)])
def test_l_historique_lit_avec_le_lecteur_choisi(monkeypatch, author, as_user):
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        cls.return_value.history.return_value = {"ok": True, "messages": []}
        kw = {} if author is None else {"author": author}
        _fn(m, "slack_read_history")(channel="G1", **kw)
        assert cls.return_value.history.call_args.kwargs["as_user"] is as_user
    finally:
        patcher.stop()


def test_le_fil_lit_avec_le_lecteur_choisi(monkeypatch):
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        cls.return_value.replies.return_value = {
            "ok": True, "messages": [{"ts": "1.0", "thread_ts": "1.0"}]}
        out = _fn(m, "slack_read_thread")(channel="G1", thread_ts="1.0", author="me")
        assert cls.return_value.replies.call_args.kwargs["as_user"] is True
        assert out["parent"]["ts"] == "1.0"
    finally:
        patcher.stop()


def test_la_liste_des_canaux_lit_avec_le_lecteur_choisi(monkeypatch):
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        cls.return_value.list_channels.return_value = []
        _fn(m, "slack_list_channels")(types="private_channel", author="me")
        assert cls.return_value.list_channels.call_args.kwargs["as_user"] is True
    finally:
        patcher.stop()


def test_canal_introuvable_par_l_app_dit_qu_on_peut_lire_en_moi(monkeypatch):
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        cls.return_value.history.side_effect = SlackError("channel_not_found")
        with pytest.raises(Exception) as e:
            _fn(m, "slack_read_history")(channel="G1")
    finally:
        patcher.stop()
    assert 'author="me"' in error_taxonomy.classify(e.value).message


def test_canal_introuvable_en_moi_ne_renvoie_pas_vers_moi(monkeypatch):
    """Déjà lu avec son propre accès : proposer `author="me"` tournerait en rond."""
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        cls.return_value.history.side_effect = SlackError("channel_not_found")
        with pytest.raises(Exception) as e:
            _fn(m, "slack_read_history")(channel="G1", author="me")
    finally:
        patcher.stop()
    message = error_taxonomy.classify(e.value).message
    assert "with your own access" in message and "you are not a member" in message


@pytest.mark.parametrize("author,as_user", [("me", True), ("app", False)])
def test_ou_est_arrive_le_message_se_lit_avec_l_auteur_de_l_envoi(monkeypatch, author, as_user):
    m, cls, patcher = _monte(monkeypatch, "xoxb-1", "xoxp-1")
    try:
        client = cls.return_value
        client.post_message.return_value = {"ok": True, "ts": "1.2"}
        client.channel_info.return_value = {"ok": True, "channel": {
            "id": "G1", "name": "prive", "is_im": False, "is_ext_shared": False}}
        out = _fn(m, "slack_post_message")(channel="G1", text="x", author=author)
        assert client.channel_info.call_args.kwargs["as_user"] is as_user
    finally:
        patcher.stop()
    assert out["_channel"]["name"] == "prive"
