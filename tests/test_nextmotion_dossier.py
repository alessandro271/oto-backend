"""`nextmotion_dossier` — le dossier du patient, en lecture seule, pour les admins de l'org.

Ce que ce fichier verrouille :
- le routage de chaque `op` vers la bonne lecture du client, et ses arguments ;
- un argument requis manquant nommé, un argument que l'op n'emploie pas REFUSÉ ;
- la garde admin DANS l'outil (défense en profondeur), posée avant tout appel au client ;
- la déclaration de lecture sensible : l'outil est marqué, `nature` est l'op, et
  `servis` rend une entrée par enregistrement, son patient et `<genre>:<id>` ;
- l'outil ne réécrit rien de ce que le client rend (la liste blanche est dans la lib).

Toutes les valeurs sont factices.
"""
import asyncio
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError

C = "00000000-0000-4000-8000-00000000000c"
P = "00000000-0000-4000-8000-0000000000ff"
X = "00000000-0000-4000-8000-00000000000d"


@pytest.fixture
def admin(monkeypatch):
    state = {"admin": True}
    monkeypatch.setattr("oto_mcp.auth.hooks.current_user_sub_from_token", lambda: "sub-1")
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: 7)
    monkeypatch.setattr(
        "oto_mcp.org_store.get_org_role",
        lambda org, sub: "org_admin" if state["admin"] and (org, sub) == (7, "sub-1")
        else ("org_member" if state.get("member") else None))
    # Un admin PLATEFORME passe `roles.is_org_admin` sur toute org : l'outil ne doit
    # jamais s'y fier.
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    return state


@pytest.fixture
def client(monkeypatch, admin):
    inst = MagicMock()
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient", lambda **kw: inst)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None: ("nm-test", False))
    return inst


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import nextmotion_dossier

    m = FastMCP("t")
    nextmotion_dossier.register(m)
    return asyncio.run(m.get_tool("nextmotion_dossier")).fn


@pytest.mark.parametrize("kwargs,method,args,kw", [
    ({"clinic_id": C, "patient_id": P}, "list_visits", (C,),
     {"patient_id": P, "visit_date": None, "limit": 50, "offset": 0}),
    ({"clinic_id": C, "visit_date": "2026-11-02", "limit": 10}, "list_visits", (C,),
     {"patient_id": None, "visit_date": "2026-11-02", "limit": 10, "offset": 0}),
    ({"op": "visit", "item_id": X}, "get_visit", (X,), {}),
    ({"op": "consultations", "clinic_id": C, "patient_id": P}, "list_consultations", (C,),
     {"patient_id": P, "limit": 50, "offset": 0}),
    ({"op": "consultation", "item_id": X}, "get_consultation", (X,), {}),
    ({"op": "treatments", "patient_id": P, "consultation_id": X}, "list_patient_treatments",
     (P,), {"consultation_id": X, "limit": 50, "offset": 0}),
    ({"op": "prescriptions", "patient_id": P}, "list_prescriptions", (P,),
     {"limit": 50, "offset": 0}),
    ({"op": "prescription", "item_id": X}, "get_prescription", (X,), {}),
    ({"op": "medical_history", "patient_id": P}, "get_medical_history", (P,), {}),
    ({"op": "consents", "clinic_id": C, "consent_form_id": X}, "list_consent_signatures",
     (C,), {"consent_form_id": X, "modified_since": None, "limit": 50, "offset": 0}),
    ({"op": "media", "patient_id": P}, "list_media_records", (P,), {"limit": 50, "offset": 0}),
    ({"op": "documents", "patient_id": P}, "list_patient_documents", (P,),
     {"limit": 50, "offset": 0}),
])
def test_each_op_routes_to_its_read(client, kwargs, method, args, kw):
    getattr(client, method).return_value = {"data": []}
    assert _tool()(**kwargs) == {"data": []}
    getattr(client, method).assert_called_once_with(*args, **kw)


def test_the_answer_is_returned_as_the_library_reduced_it(client):
    answer = {"data": {"id": X, "patient": P, "note": "n"}}
    client.get_visit.return_value = answer
    assert _tool()(op="visit", item_id=X) is answer


@pytest.mark.parametrize("kwargs,message", [
    ({"clinic_id": C}, "`patient_id` or `visit_date`"),
    ({"op": "visit"}, "`item_id`"),
    ({"op": "consultations", "clinic_id": C}, "`patient_id`"),
    ({"op": "treatments"}, "`patient_id`"),
    ({"op": "consents"}, "`clinic_id`"),
    ({"op": "visit", "item_id": X, "patient_id": P}, "does not use `patient_id`"),
    ({"op": "media", "patient_id": P, "clinic_id": C}, "does not use `clinic_id`"),
    ({"op": "visit", "item_id": X, "limit": 5}, "does not use `limit`"),
    ({"op": "medical_history", "patient_id": P, "offset": 0}, "does not use `offset`"),
])
def test_missing_or_unused_arguments_are_refused_before_any_call(client, kwargs, message):
    with pytest.raises(McpError, match=message):
        _tool()(**kwargs)
    assert client.method_calls == []


def test_a_non_admin_is_refused_before_any_call(client, admin):
    admin["admin"] = False
    with pytest.raises(McpError, match="admins only"):
        _tool()(op="medical_history", patient_id=P)
    assert client.method_calls == []


def test_a_platform_admin_who_is_not_a_member_is_refused(client, admin):
    """`roles.is_org_admin` dit oui (escalade plateforme), l'appartenance dit non."""
    admin["admin"] = False
    with pytest.raises(McpError, match="admins only"):
        _tool()(op="visits", clinic_id=C, patient_id=P)
    assert client.method_calls == []


def test_a_plain_member_is_refused(client, admin):
    admin.update(admin=False, member=True)
    with pytest.raises(McpError, match="admins only"):
        _tool()(op="visits", clinic_id=C, patient_id=P)
    assert client.method_calls == []


def test_a_call_without_an_org_is_refused(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: None)
    with pytest.raises(McpError, match="admins only"):
        _tool()(op="medical_history", patient_id=P)
    assert client.method_calls == []


def test_the_tool_is_declared_a_sensitive_read():
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401 — la déclaration est à l'import

    m = marque.marque_de("nextmotion_dossier")
    assert m is not None and m.connecteur == "nextmotion"
    assert m.patient_exige is None
    assert m.nature({"op": "prescriptions"}) == "prescriptions"
    assert m.nature({}) == "visits"


def test_servis_names_one_patient_and_record_per_row():
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.lectures_sensibles.marque import Servi
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    servis = marque.marque_de("nextmotion_dossier").servis
    rows = {"count": 2, "data": [{"id": X, "patient": P}, {"id": C, "patient": X}]}
    assert list(servis({"op": "visits"}, rows)) == [
        Servi(patient=P, dossier=f"visit:{X}"), Servi(patient=X, dossier=f"visit:{C}")]
    assert list(servis({"op": "prescription"}, {"data": {"id": X, "patient": P}})) == [
        Servi(patient=P, dossier=f"prescription:{X}")]
    assert list(servis({"op": "medical_history"},
                       {"data": {"patient": P, "answers": []}})) == [
        Servi(patient=P, dossier=f"medical_history:{P}")]
    assert list(servis({"op": "media"}, {"data": []})) == []


def test_a_treatment_served_without_a_patient_is_refused_by_the_guard():
    """Op de soins : la réponse amont ne nomme pas le patient, la lib le recopie. Si un
    élément arrivait sans patient, la garde refuse la lecture — rien n'est rendu."""
    from oto_mcp.lectures_sensibles import garde, marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    appel = garde.Appel(marque=marque.marque_de("nextmotion_dossier"), sub="sub-1",
                        courriel=None, token_kind="oauth", org_id=7,
                        args={"op": "treatments", "patient_id": P})
    with pytest.raises(garde.RefusLectureSensible) as e:
        garde.lignes(appel, {"count": 1, "data": [{"id": X, "notes": "n"}]}, "uid-1")
    assert e.value.code == garde.PATIENT_INCONNU
    ok = garde.lignes(appel, {"count": 1, "data": [{"id": X, "patient": P}]}, "uid-1")
    assert [(r["patient"], r["dossier"], r["nature"]) for r in ok] == [
        (P, f"treatment:{X}", "treatments")]


def test_a_row_without_a_patient_is_left_for_the_guard_to_refuse():
    """`servis` n'invente pas de patient : la garde refuse alors la lecture
    (`sensitive_read_patient_unknown`), rien n'est rendu."""
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    servis = marque.marque_de("nextmotion_dossier").servis
    assert [s.patient for s in servis({"op": "visit"}, {"data": {"id": X}})] == [None]


# --- contre le VRAI client : ce qui sort de la lib sort de l'outil, rien de plus -----

URL = "https://media.example.test/secret.jpg?sig=x"
INLINE = "data:image/png;base64,iVBORw0KGgo="
S = "SENTINELLE-DOSSIER"


def _vrai_client(monkeypatch, admin, payload):
    """Le vrai `NextmotionClient`, transport HTTP remplacé : la liste blanche jouée est
    celle de la lib épinglée."""
    import json as _json

    class _Resp:
        status_code = 200
        headers = {"Content-Type": "application/json"}
        content = _json.dumps(payload).encode()
        text = content.decode()

        def json(self):
            return payload

    monkeypatch.setattr("requests.Session.request", lambda self, m, u, **kw: _Resp())
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None: ("nm-test", False))


def test_a_poisoned_visit_leaves_no_url_inline_file_nor_unlisted_field(monkeypatch, admin):
    import json as _json

    fichier = {"id": X, "file_uti": "public.jpeg", "file_size": 1, "media_file": URL}
    _vrai_client(monkeypatch, admin, {"count": 1, "next": None, "data": [{
        "id": X, "patient": {"id": P, "email": S, "photograph": fichier},
        "note": f"<img src=\"{INLINE}\">", "text_note": "ok", "audio": fichier,
        "document": fichier, "audio_transcript": "ok", "color": S, "nouveau": S,
        "visit_type": {"id": C, "subject": "Bilan", "price": S},
        "quickfill_fields": {"a": [{"q_id": "q1", "val": INLINE}]},
        "quickfill_fields_tmpl": {"q": [{"id": "q1", "val": "Croquis", "type": 6,
                                         "nouveau": S}]}}]})
    out = _tool()(clinic_id=C, patient_id=P)
    texte = _json.dumps(out)
    assert URL not in texte and "media_file" not in texte
    assert "data:" not in texte and S not in texte
    assert out["data"][0]["patient"] == P


def test_fields_keeps_the_patient_for_the_log(monkeypatch, admin):
    _vrai_client(monkeypatch, admin, {"count": 1, "next": None, "data": [
        {"id": X, "patient": {"id": P}, "name": "Bilan"}]})
    out = _tool()(op="consultations", clinic_id=C, patient_id=P, fields=["name"])
    assert out["data"] == [{"id": X, "patient": P, "name": "Bilan"}]
