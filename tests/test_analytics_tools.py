"""Tool `analytics` (dixième service Google, 2026-12-09) : GA4 par la connexion Google.

Ce que ce fichier verrouille :
1. LECTURE SEULE — l'outil est annoté LECTURE, ses ops sont les cinq lectures du
   connecteur `google_analytics`, et le consentement demandé est `analytics.readonly`
   du service `analytics` ;
2. le JETON — celui du compte Google de la personne, dans l'en-tête `Authorization`,
   jamais échangé contre un autre (aucun appel au serveur de jetons) ;
3. les MÊMES réponses que les outils `ga4_*` : les deux servent les mêmes fonctions ;
4. les refus AVANT tout appel (op sans propriété, rapport sans métrique) et les refus
   Google NOMMÉS pour un utilisateur Google (pas d'accès, scope non accordé, jeton
   rejeté, API non activée).

`requests.Session.request` remplacé : ni serveur, ni coffre, ni Google.
"""
import asyncio
import json

import pytest
import requests

from oto_mcp.mcp_errors import McpError

PROP = "properties/123456789"


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import analytics as T

    m = FastMCP("t")
    T.register(m)
    return asyncio.run(m.get_tool("analytics"))


def _call(**kw):
    return asyncio.run(_tool().fn(**kw))


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self.content = json.dumps(body).encode() if body is not None else b""
        self._body = body
        self.text = self.content.decode()

    def json(self):
        return self._body


def _google_error(code, status, message, reason=None):
    err = {"code": code, "status": status, "message": message}
    if reason:
        err["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                           "reason": reason}]
    return {"error": err}


@pytest.fixture
def google(monkeypatch):
    from oto_mcp.tools import analytics as T

    class _Google:
        def __init__(self):
            self.calls = []
            self.replies = [(200, {})]

        def __call__(self, method, url, **kw):
            self.calls.append({"method": method, "url": url, **kw})
            reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return _Resp(*reply)

    g = _Google()
    monkeypatch.setattr(requests.Session, "request",
                        lambda session, method, url, **kw: g(method, url, **kw))
    monkeypatch.setattr(T, "_token_for_user", lambda account=None: "ya29.jeton")
    return g


# --- 1. lecture seule ---------------------------------------------------------------

def test_l_outil_est_une_lecture_aux_cinq_ops_du_compte_de_service():
    tool = _tool()
    assert tool.annotations.readOnlyHint is True
    ops = tool.parameters["properties"]["op"]
    enum = ops.get("enum") or [e for a in ops.get("anyOf", []) for e in a.get("enum", [])]
    assert set(enum) == {"properties", "report", "realtime", "metadata", "key_events"}
    assert tool.description and "read-only" in tool.description


def test_le_consentement_est_analytics_readonly_seul_depuis_sa_carte():
    from oto_mcp.auth import google as G

    scope = "https://www.googleapis.com/auth/analytics.readonly"
    assert G.SERVICE_SCOPES["analytics"] == (scope,)
    assert scope in G.KNOWN_SCOPES
    assert G.services_granted(scope) == ["analytics"]
    assert G.SERVICE_LABELS["analytics"] == "Google Analytics (Google sign-in)"


def test_le_jeton_est_celui_du_service_analytics(monkeypatch):
    from oto_mcp.tools import analytics as T

    vus = []

    class _Creds:
        token = "ya29.x"

    def credentials_for(sub, account=None, service=None):
        vus.append((sub, account, service))
        return _Creds()

    monkeypatch.setattr(T.access, "current_user_sub_or_raise", lambda: "u1")
    monkeypatch.setattr(T.google_oauth, "credentials_for", credentials_for)
    assert T._token_for_user("a@x.test") == "ya29.x"
    assert vus == [("u1", "a@x.test", "analytics")]


def test_un_compte_qui_na_pas_autorise_analytics_est_un_refus_nomme(monkeypatch):
    from oto_mcp.tools import analytics as T

    def credentials_for(sub, account=None, service=None):
        raise RuntimeError("has not yet authorized Google Analytics")

    monkeypatch.setattr(T.access, "current_user_sub_or_raise", lambda: "u1")
    monkeypatch.setattr(T.google_oauth, "credentials_for", credentials_for)
    with pytest.raises(McpError, match="Google Analytics"):
        T._token_for_user()


# --- 2 & 3. jeton et réponses ------------------------------------------------------------

def test_properties_par_defaut_jeton_en_entete_sans_echange(google):
    google.replies = [(200, {"accountSummaries": [
        {"account": "accounts/1", "displayName": "Client A",
         "propertySummaries": [{"property": PROP, "displayName": "Site A"}]},
        {"account": "accounts/2", "displayName": "Client B",
         "propertySummaries": [{"property": "properties/2", "displayName": "Site B"}]}]})]
    out = _call()
    assert out["property_count"] == 2
    assert [a["account"] for a in out["accounts"]] == ["accounts/1", "accounts/2"]
    (c,) = google.calls
    assert c["url"].endswith("/v1beta/accountSummaries")
    assert c["headers"]["Authorization"] == "Bearer ya29.jeton"
    assert "ya29" not in c["url"] and "oauth2" not in c["url"]


def test_report_rend_la_meme_table_que_ga4_report(google):
    google.replies = [(200, {
        "dimensionHeaders": [{"name": "eventName"}],
        "metricHeaders": [{"name": "eventCount", "type": "TYPE_INTEGER"}],
        "rows": [{"dimensionValues": [{"value": "page_view"}],
                  "metricValues": [{"value": "42"}]}],
        "rowCount": 1})]
    out = _call(op="report", property="123456789", metrics=["eventCount"],
                dimensions=["eventName"])
    assert out["columns"] == ["eventName", "eventCount"]
    assert out["rows"] == [["page_view", 42]]
    assert out["date_range"] == "30daysAgo → yesterday"
    (c,) = google.calls
    assert c["method"] == "POST" and c["url"].endswith(f"/v1beta/{PROP}:runReport")


@pytest.mark.parametrize("op, motif", [
    ("report", "requires property"),
    ("realtime", "requires property"),
    ("metadata", "requires property"),
    ("key_events", "requires property"),
])
def test_refus_avant_tout_appel_sans_propriete(google, op, motif):
    with pytest.raises(McpError, match=motif):
        _call(op=op)
    assert google.calls == []


def test_un_rapport_sans_metrique_est_refuse_avant_tout_appel(google):
    with pytest.raises(McpError, match="requires metrics"):
        _call(op="report", property="123456789")
    assert google.calls == []


# --- 4. refus Google nommés pour un utilisateur ----------------------------------------

@pytest.mark.parametrize("status, corps, motif", [
    (403, _google_error(403, "PERMISSION_DENIED", "User does not have sufficient permissions"),
     "Your Google user has no access"),
    (403, _google_error(403, "PERMISSION_DENIED", "Request had insufficient authentication "
                        "scopes.", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"),
     "has not granted Google Analytics read access"),
    (403, _google_error(403, "PERMISSION_DENIED", "API has not been used", "SERVICE_DISABLED"),
     "sign-in app"),
    (401, _google_error(401, "UNAUTHENTICATED", "Invalid Credentials"),
     "reconnect it from the « Google Analytics \\(Google sign-in\\) » card"),
    (400, _google_error(400, "INVALID_ARGUMENT", "Field fauxNom is not a valid metric."),
     "analytics\\(op=\"metadata\"\\)"),
    (429, _google_error(429, "RESOURCE_EXHAUSTED", "quota"), "quota"),
])
def test_refus_google_nommes(google, status, corps, motif):
    google.replies = [(status, corps)]
    with pytest.raises(McpError, match=motif) as ei:
        _call(op="report", property="123456789", metrics=["sessions"])
    assert "service account" not in str(ei.value)


def test_chaque_description_dit_quand_prendre_l_autre():
    """Deux connecteurs, une même API : chacun dit lequel prendre selon l'accès — la
    connexion Google de la personne ou le compte de service de l'org."""
    from fastmcp import FastMCP
    from oto_mcp.tools import google_analytics as SA

    assert "`ga4_*`" in _tool().description
    m = FastMCP("t")
    SA.register(m)
    assert "`analytics`" in asyncio.run(m.get_tool("ga4_properties")).description
