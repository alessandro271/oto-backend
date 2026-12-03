"""`drive_act(op="replace_content")` : remplacer le contenu d'un fichier Drive en gardant
son id (nouvelle révision).

Le besoin : un agent modifie un .docx du Drive d'une personne et le redépose sans casser
son lien — `drive_file(op="upload")` crée toujours un NOUVEAU fichier. L'outil est un
acteur à part (`<ns>_act`, `lecture.ACTE`), à blanc par défaut, et refuse un fichier
Google natif (un upload de média réimporterait tout son contenu). Service Google mocké,
aucun réseau.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_SOURCE = {"kind": "project_file", "project_id": 1, "file_id": "pf-1"}


def _register():
    from fastmcp import FastMCP
    from oto_mcp.tools import drive as D

    m = FastMCP("t")
    D.register(m)
    return m


def _tool():
    return asyncio.run(_register().get_tool("drive_act"))


def _call(**kwargs):
    return asyncio.run(_tool().fn(**kwargs))


@pytest.fixture
def client(monkeypatch):
    """Faux `DriveClient` (son `service` Google compris) et source résolue en .docx."""
    from oto_mcp.tools import drive as D

    inst = MagicMock()
    monkeypatch.setattr(D, "_client_for_user", lambda account=None: inst)
    inst.get_file_metadata.return_value = {
        "id": "f1", "name": "contrat.docx", "mimeType": _DOCX, "size": "1200",
        "modifiedTime": "2026-12-01T10:00:00Z", "webViewLink": "https://drive/f1",
        "owners": [{"emailAddress": "x@example.com"}]}
    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"nouveau contenu", filename="contrat-v2.docx", mime=_DOCX))
    inst.service.files.return_value.update.return_value.execute.return_value = {
        "id": "f1", "name": "contrat.docx", "mimeType": _DOCX, "headRevisionId": "r2"}
    return inst


def _update(client):
    return client.service.files.return_value.update


def test_l_outil_agit_et_le_client_le_fait_confirmer():
    a = _tool().annotations
    assert (a.readOnlyHint, a.destructiveHint, a.openWorldHint) == (False, True, True)


def test_a_blanc_par_defaut_decrit_sans_rien_ecrire(client):
    out = _call(op="replace_content", file_id="f1", source=_SOURCE)
    assert out["dry_run"] is True
    assert out["file"] == {"id": "f1", "name": "contrat.docx", "mimeType": _DOCX,
                           "size": "1200", "modifiedTime": "2026-12-01T10:00:00Z",
                           "webViewLink": "https://drive/f1"}
    assert out["incoming"] == {"filename": "contrat-v2.docx", "mimeType": _DOCX,
                               "size": len(b"nouveau contenu")}
    _update(client).assert_not_called()
    client.upload_bytes.assert_not_called()


def test_le_remplacement_garde_l_id_et_la_revision(client):
    out = _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    _update(client).assert_called_once()
    kw = _update(client).call_args.kwargs
    assert kw["fileId"] == "f1"
    assert kw["keepRevisionForever"] is True
    assert kw["supportsAllDrives"] is True
    # Aucune métadonnée : nom, dossier et partages restent ceux du fichier.
    assert "body" not in kw
    media = kw["media_body"]
    assert media.mimetype() == _DOCX
    assert media.getbytes(0, media.size()) == b"nouveau contenu"
    assert out["id"] == "f1"
    # Jamais un nouveau fichier à la place.
    client.upload_bytes.assert_not_called()
    client.service.files.return_value.create.assert_not_called()


@pytest.mark.parametrize("mime", ["application/vnd.google-apps.document",
                                  "application/vnd.google-apps.spreadsheet",
                                  "application/vnd.google-apps.folder"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_un_fichier_google_natif_est_refuse(client, mime, dry_run):
    client.get_file_metadata.return_value = {"id": "f1", "name": "Note", "mimeType": mime}
    with pytest.raises(McpError) as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=dry_run)
    msg = str(e.value)
    assert "Google-native" in msg and "Docs" in msg and "Sheets" in msg
    _update(client).assert_not_called()


def test_une_source_d_un_autre_type_est_refusee(client, monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"%PDF", filename="contrat.pdf", mime="application/pdf"))
    with pytest.raises(McpError, match="keeps its type"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    _update(client).assert_not_called()


def test_une_source_sans_type_prend_celui_du_fichier(client, monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"x", filename="sans-extension", mime="application/octet-stream"))
    _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    assert _update(client).call_args.kwargs["media_body"].mimetype() == _DOCX


def test_un_refus_de_google_devient_un_refus_nomme(client):
    _update(client).return_value.execute.side_effect = RuntimeError("403 forbidden")
    with pytest.raises(McpError, match="refused to replace the content of 'f1'"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)


def test_un_compte_sans_drive_est_refuse(monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")

    def _refus(sub, account=None, service=None):
        raise RuntimeError("jane@example.com has not authorized Google Drive")

    monkeypatch.setattr(D.google_oauth, "credentials_for", _refus)
    with pytest.raises(McpError, match="has not authorized Google Drive"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
