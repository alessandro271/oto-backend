"""Les types qu'un FICHIER DE PROJET accepte — liste explicite jugée sur les octets
(CASA 5.2.1).

Trois chemins rangent un fichier dans un projet ; tous passent par
`media_store.type_de_fichier_projet` et refusent 415 `file_type` ce qui n'est pas dans
`media_store.PROJECT_FILE_TYPES` :

1. le dépôt du tableau de bord, `POST /api/me/projects/{id}/files` ;
2. le lien signé, `PUT|POST /api/upload/{token}` target=project_file — jugé AVANT la
   consommation du jeton (un refus ne brûle pas le lien) ;
3. `oto_import` target=project_file, par `upload_tokens.deposer_fichier_projet`.

Ce qui est tenu : un type attendu passe sur chaque surface ; un HTML, un SVG à script,
un exécutable (ELF, PE), un ZIP quelconque déguisé en docx, un OLE sans flux Word sont
refusés MÊME quand le type déclaré ou l'extension mentent.
"""
from __future__ import annotations

import io
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import access, db, garde_identite, media_store, ownership, upload_tokens as ut
from oto_mcp.api import base, projects
from oto_mcp.api import uploads as api_uploads

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _zip(entrees: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for nom, contenu in entrees.items():
            # Date FIGÉE : sinon les octets (donc les ids de test) changent d'un
            # worker xdist à l'autre et la collecte diverge.
            z.writestr(zipfile.ZipInfo(nom, date_time=(2026, 1, 1, 0, 0, 0)), contenu)
    return buf.getvalue()


VRAI_DOCX = _zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})
VRAI_XLSX = _zip({"[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<workbook/>"})
VRAI_ODT = _zip({"mimetype": "application/vnd.oasis.opendocument.text",
                 "content.xml": "<office:document-content/>"})
JAR_DEGUISE = _zip({"META-INF/MANIFEST.MF": "Main-Class: X\n", "X.class": b"\xca\xfe\xba\xbe"})
ZIP_AVEC_EXE = _zip({"setup.exe": b"MZ\x90\x00" + b"\x00" * 60})
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
VRAI_DOC = OLE + b"\x00" * 64 + "WordDocument".encode("utf-16-le") + b"\x00" * 32
MSI = OLE + b"\x00" * 64 + "SummaryInformation".encode("utf-16-le") + b"\x00" * 32

PDF = b"%PDF-1.7\n1 0 obj\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
MP3 = b"ID3\x04\x00" + b"\x00" * 16
HTML = b"<!doctype html><html><script>alert(1)</script></html>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
ELF = b"\x7fELF\x02\x01\x01" + b"\x00" * 32
PE = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 32
HTML_UTF16 = "﻿<html><script>alert(1)</script></html>".encode("utf-16-le")


# ── le juge, seul ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data,declare,nom,attendu", [
    (PDF, "application/pdf", "r.pdf", "application/pdf"),
    (PDF, None, "r.pdf", "application/pdf"),
    (b"a,b\n1,2\n", "text/csv", "t.csv", "text/csv"),
    (b"a,b\n1,2\n", "application/octet-stream", "t.csv", "text/csv"),
    (b"# Titre\n", None, "notes.md", "text/markdown"),
    (b'{"a": 1}', "application/json", "d.json", "application/json"),
    (b"a\tb\n", None, "t.tsv", "text/tab-separated-values"),
    (VRAI_DOCX, DOCX, "c.docx", DOCX),
    (VRAI_DOCX, "application/octet-stream", "c.docx", DOCX),
    (VRAI_XLSX, XLSX, "c.xlsx", XLSX),
    (VRAI_ODT, None, "c.odt", "application/vnd.oasis.opendocument.text"),
    (VRAI_DOC, "application/msword", "c.doc", "application/msword"),
    (PNG, "application/octet-stream", "x.bin", "image/png"),
    (MP4, "video/mp4", "film.mp4", "video/mp4"),
    (MP3, None, "appel.mp3", "audio/mpeg"),
    # Les encodages qu'`oto_import` lit déjà (`csv_tolerant.decode`) : export Excel
    # Windows (cp1252) et UTF-16 avec BOM.
    ("nom;ville\nRené;Besançon\n".encode("cp1252"), "text/csv", "export.csv", "text/csv"),
    ("nom;ville\nRené;Besançon\n".encode("cp1252"), None, "export.csv", "text/csv"),
    ("\ufeffnom\tville\nRené\tLyon\n".encode("utf-16-le"), None, "e.tsv",
     "text/tab-separated-values"),
])
def test_un_type_attendu_passe(data, declare, nom, attendu):
    assert media_store.type_de_fichier_projet(data, declare, nom) == attendu


@pytest.mark.parametrize("data,declare,nom", [
    (HTML, "text/html", "page.html"),
    (HTML, "text/plain", "notes.txt"),          # le type déclaré ment
    (HTML, "text/csv", "evil.csv"),             # l'extension ment
    (SVG, "image/svg+xml", "logo.svg"),
    (SVG, "image/png", "logo.png"),
    (ELF, "application/pdf", "rapport.pdf"),
    (PE, "application/octet-stream", "setup.exe"),
    (PE, "application/pdf", "facture.pdf"),
    (JAR_DEGUISE, DOCX, "contrat.docx"),        # ZIP quelconque déclaré docx
    (ZIP_AVEC_EXE, DOCX, "contrat.docx"),
    (ZIP_AVEC_EXE, "application/zip", "a.zip"),  # les archives ne sont pas attendues
    (MSI, "application/msword", "c.doc"),       # OLE sans flux WordDocument
    (HTML_UTF16, "text/plain", "notes.txt"),    # FF FE n'est pas une trame MP3
    (HTML_UTF16, "audio/mpeg", "a.mp3"),
    ("<html><body>Été</body></html>".encode("cp1252"), "text/csv", "evil.csv"),
    (b"a,b\n\xe9\x01\x02\x03\x04binaire\x7f", "text/csv", "x.csv"),  # ni UTF-8 ni texte propre
    (b"\x1f\x8b\x08\x00", "application/gzip", "a.gz"),
    (b"#!/bin/sh\nrm -rf /\n", "application/x-sh", "x.sh"),
])
def test_un_type_non_attendu_est_refuse_415(data, declare, nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(data, declare, nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_la_liste_est_une_constante_nommee_sans_type_actif():
    actifs = {"text/html", "image/svg+xml", "application/xml", "text/xml",
              "application/javascript", "text/javascript", "application/zip",
              "application/octet-stream", "application/x-msdownload"}
    assert not (actifs & media_store.PROJECT_FILE_TYPES)


# ── surface 1 : le dépôt du tableau de bord ─────────────────────────────────────

class _Claims:
    def __init__(self, sub):
        self.claims = {"sub": sub, "email": f"{sub}@projets.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token):
        return _Claims(token)


@pytest.fixture
def ecrits(monkeypatch):
    journal = {"objets": [], "lignes": []}
    monkeypatch.setattr(db, "get_suspension", lambda sub: None)
    monkeypatch.setattr(base, "alias_drain_armed", lambda: False)
    monkeypatch.setattr(db, "upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(access, "current_org", lambda sub: 3)
    monkeypatch.setattr(db, "get_project_by_id", lambda pid: {"id": pid, "name": "P"})
    monkeypatch.setattr(ownership, "visible_in_org", lambda *a: True)
    monkeypatch.setattr(ownership, "can_access", lambda *a, **k: True)

    def _upload_object(prefix, owner_id, data, content_type, filename, *, max_bytes=None):
        journal["objets"].append(content_type)
        return f"{prefix}/{owner_id}/k/{filename}"

    def _add(pid, key, filename, **kw):
        journal["lignes"].append(kw)
        return {"id": 1, "project_id": pid, "s3_key": key, "filename": filename,
                "mime": kw.get("mime")}

    monkeypatch.setattr(media_store, "upload_object", _upload_object)
    monkeypatch.setattr(media_store, "presign_get", lambda key, **kw: "https://m.invalid/x")
    monkeypatch.setattr(db, "add_project_file", _add)
    monkeypatch.setattr(db, "log_project_activity", lambda *a, **k: None)
    monkeypatch.setattr(db, "consume_upload_token", lambda jti: journal.setdefault(
        "consommes", []).append(jti) or True)
    monkeypatch.setattr(garde_identite, "refus", lambda sub, *a, **k: None)
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-test-" + "x" * 32)
    return journal


@pytest.fixture
def tableau_de_bord(ecrits):
    v = _Verifier()
    return TestClient(Starlette(routes=[Route(
        "/api/me/projects/{project_id:int}/files",
        base.bind(projects.project_files_upload, verifier=v), methods=["POST"])]))


def test_tableau_de_bord_accepte_un_pdf(tableau_de_bord, ecrits):
    r = tableau_de_bord.post("/api/me/projects/42/files",
                             files={"file": ("r.pdf", PDF, "application/pdf")},
                             headers={"Authorization": "Bearer u1"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == ["application/pdf"]


@pytest.mark.parametrize("nom,data,declare", [
    ("page.html", HTML, "text/html"),
    ("notes.txt", HTML, "text/plain"),
    ("logo.png", SVG, "image/png"),
    ("rapport.pdf", ELF, "application/pdf"),
    ("facture.pdf", PE, "application/pdf"),
    ("contrat.docx", JAR_DEGUISE, DOCX),
])
def test_tableau_de_bord_refuse_415_sans_rien_ecrire(tableau_de_bord, ecrits, nom, data,
                                                     declare):
    r = tableau_de_bord.post("/api/me/projects/42/files",
                             files={"file": (nom, data, declare)},
                             headers={"Authorization": "Bearer u1"})
    assert r.status_code == 415, r.text
    assert r.json()["error"] == "file_type"
    assert ecrits["objets"] == [] and ecrits["lignes"] == []


# ── surface 2 : le lien signé ───────────────────────────────────────────────────

@pytest.fixture
def lien_signe(ecrits, monkeypatch):
    monkeypatch.setattr(ut, "check_target_access", lambda sub, target: None)
    app = Starlette(routes=[Route("/api/upload/{token}", api_uploads.upload_receive,
                                  methods=["PUT", "POST"])])
    return TestClient(app)


def _jeton(filename, content_type=None):
    target = {"kind": "project_file", "project_id": 42, "filename": filename,
              "title": None, "description": None, "content_type": content_type}
    return ut.sign("u1", 3, target)[0]


def test_lien_signe_accepte_un_csv_pousse_par_curl(lien_signe, ecrits):
    r = lien_signe.put(f"/api/upload/{_jeton('t.csv')}", content=b"a,b\n1,2\n",
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == ["text/csv"]


def test_lien_signe_accepte_un_docx_en_multipart(lien_signe, ecrits):
    r = lien_signe.post(f"/api/upload/{_jeton('c.docx')}",
                        files={"file": ("c.docx", VRAI_DOCX, DOCX)})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [DOCX]


@pytest.mark.parametrize("nom,mint_ct,data,ct", [
    ("page.html", None, HTML, "text/html"),
    ("notes.txt", "text/plain", HTML, "text/plain"),
    ("logo.svg", "image/svg+xml", SVG, "image/svg+xml"),
    ("rapport.pdf", "application/pdf", ELF, "application/pdf"),
    ("setup.exe", None, PE, "application/octet-stream"),
    ("contrat.docx", DOCX, ZIP_AVEC_EXE, DOCX),
])
def test_lien_signe_refuse_415_avant_de_bruler_le_jeton(lien_signe, ecrits, nom, mint_ct,
                                                        data, ct):
    r = lien_signe.put(f"/api/upload/{_jeton(nom, mint_ct)}", content=data,
                       headers={"Content-Type": ct})
    assert r.status_code == 415, r.text
    assert r.json()["error"] == "file_type"
    assert ecrits["objets"] == [] and ecrits["lignes"] == []
    assert not ecrits.get("consommes"), "un fichier refusé ne doit pas consommer le lien"


def test_lien_signe_refuse_aussi_en_multipart(lien_signe, ecrits):
    r = lien_signe.post(f"/api/upload/{_jeton('notes.txt')}",
                        files={"file": ("notes.txt", HTML, "text/plain")})
    assert r.status_code == 415, r.text
    assert ecrits["objets"] == []


# ── surface 3 : le dépôt partagé (`oto_import`, `materialize`) ─────────────────

def test_deposer_fichier_projet_refuse_meme_appele_directement(ecrits):
    target = {"kind": "project_file", "project_id": 42, "filename": "r.pdf"}
    with pytest.raises(ut.UploadError) as e:
        ut.deposer_fichier_projet("u1", target, ELF, "application/pdf")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert ecrits["objets"] == []
    row = ut.deposer_fichier_projet("u1", target, PDF, "application/pdf")
    assert row["mime"] == "application/pdf"


def _zip_compresse(entrees: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for nom, contenu in entrees.items():
            # Date FIGÉE : sinon les octets (donc les ids de test) changent d'un
            # worker xdist à l'autre et la collecte diverge.
            z.writestr(zipfile.ZipInfo(nom, date_time=(2026, 1, 1, 0, 0, 0)), contenu,
                       compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def test_une_bombe_dans_l_entree_mimetype_n_est_jamais_lue_en_entier():
    """Une entrée `mimetype` de 200 Mo (quelques centaines de Ko compressés) : la
    lecture bornée n'en lit que quelques octets, et le fichier est refusé 415."""
    bombe = _zip_compresse({"mimetype": b"\x00" * (200 * 1024 * 1024)})
    assert len(bombe) < 1024 * 1024
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(
            bombe, "application/vnd.oasis.opendocument.text", "c.odt")
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_une_entree_zip_corrompue_est_un_415_pas_un_500():
    sain = _zip_compresse({"mimetype": b"application/vnd.oasis.opendocument.text" * 50})
    # Les octets compressés de l'entrée, abîmés : `zlib.error` à la lecture.
    debut = sain.index(b"mimetype") + len(b"mimetype")
    abime = sain[:debut] + bytes(b ^ 0xFF for b in sain[debut:debut + 40]) + sain[debut + 40:]
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(
            abime, "application/vnd.oasis.opendocument.text", "c.odt")
    assert (e.value.status, e.value.code) == (415, "file_type")
