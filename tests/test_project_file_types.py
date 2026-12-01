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
un exécutable (ELF, PE), un ZIP quelconque déclaré docx, un OLE sans flux Word sont
refusés MÊME quand le type déclaré ou l'extension disent autre chose ; et le nom du
fichier doit porter une extension admise pour le type attesté
(`media_store.PROJECT_FILE_EXTENSIONS`), sinon 415 aussi, sans rien écrire.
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
VRAI_PPTX = _zip({"[Content_Types].xml": "<Types/>",
                  "ppt/presentation.xml": "<p:presentation/>"})
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
VRAI_ODT = _zip({"mimetype": "application/vnd.oasis.opendocument.text",
                 "content.xml": "<office:document-content/>"})
JAR_DEGUISE = _zip({"META-INF/MANIFEST.MF": "Main-Class: X\n", "X.class": b"\xca\xfe\xba\xbe"})
ZIP_AVEC_EXE = _zip({"setup.exe": b"MZ\x90\x00" + b"\x00" * 60})
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
VRAI_DOC = OLE + b"\x00" * 64 + "WordDocument".encode("utf-16-le") + b"\x00" * 32
MSI = OLE + b"\x00" * 64 + "SummaryInformation".encode("utf-16-le") + b"\x00" * 32

MSG = OLE + b"\x00" * 64 + "__properties_version1.0".encode("utf-16-le") + b"\x00" * 32
EML = (b"Return-Path: <a@exemple.invalid>\r\nFrom: A <a@exemple.invalid>\r\n"
       b"To: b@exemple.invalid\r\nSubject: Compte rendu\r\n\tde la reunion\r\n"
       b"Date: Tue, 1 Dec 2026 10:00:00 +0100\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: text/html; charset=utf-8\r\n\r\n<html><body>Bonjour</body></html>\r\n")
AAC = b"\xff\xf1\x50\x80\x02\x1f\xfc" + b"\x00" * 32  # trame ADTS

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
    (PNG, "application/octet-stream", "capture.png", "image/png"),
    (PNG, "application/octet-stream", "capture.PNG", "image/png"),
    (PDF, "application/pdf", "rapport", "application/pdf"),   # sans extension
    (MP4, "application/octet-stream", "film.mov", "video/quicktime"),
    (b"a,b\n1,2\n", "text/plain", "t.csv", "text/plain"),   # un texte, une extension texte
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
    (HTML, "message/rfc822", "page.eml"),       # un HTML n'est pas un message
    (SVG, "application/vnd.ms-outlook", "logo.msg"),
    (VRAI_DOC, "application/vnd.ms-outlook", "m.msg"),  # OLE sans flux de message
    (b"Bonjour\n", "message/rfc822", "m.eml"),     # aucun en-tete
])
def test_un_type_non_attendu_est_refuse_415(data, declare, nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(data, declare, nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


# ── le nom confronté au type attesté ────────────────────────────────────────────

@pytest.mark.parametrize("data,declare,nom", [
    (PDF, "application/pdf", "rapport.html"),
    (PDF, "application/pdf", "rapport.exe"),
    (PDF, None, "rapport.svg"),
    (PNG, "image/png", "logo.svg"),
    (PNG, "application/octet-stream", "x.bin"),
    (b"a,b\n1,2\n", "text/csv", "t.html"),
    (b"a,b\n1,2\n", "text/plain", "t.js"),
    (VRAI_DOCX, DOCX, "c.xlsx"),
    (VRAI_DOCX, DOCX, "c.docm"),
    (MP4, "video/mp4", "film.mp3"),
    (MSG, "application/vnd.ms-outlook", "m.doc"),
    (EML, "message/rfc822", "m.txt"),
    (PDF, "application/pdf", "rapport.pdf."),
    (PDF, "application/pdf", "rapport.pdf "),
])
def test_une_extension_incoherente_avec_le_type_atteste_est_refusee_415(data, declare, nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(data, declare, nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_le_refus_d_extension_nomme_celles_du_type():
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(PDF, "application/pdf", "rapport.html")
    assert ".html" in str(e.value) and ".pdf" in str(e.value)


def test_chaque_type_admis_a_ses_extensions_et_chaque_proposition_est_admise():
    assert media_store.PROJECT_FILE_TYPES == frozenset(media_store.PROJECT_FILE_EXTENSIONS)
    for ctype, extensions in media_store.PROJECT_FILE_EXTENSIONS.items():
        assert extensions and all(x.startswith(".") and x == x.lower() for x in extensions)
    for ext, ctype in media_store._EXTENSION_TYPE.items():
        assert ext in media_store.PROJECT_FILE_EXTENSIONS[ctype], (ext, ctype)


# ── messages et AAC ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data,declare,nom,attendu", [
    (MSG, "application/vnd.ms-outlook", "m.msg", "application/vnd.ms-outlook"),
    (MSG, "application/octet-stream", "m.msg", "application/vnd.ms-outlook"),
    (MSG, None, "M.MSG", "application/vnd.ms-outlook"),
    (EML, "message/rfc822", "m.eml", "message/rfc822"),
    (EML, None, "m.eml", "message/rfc822"),
    (EML, "text/plain", "m.eml", "message/rfc822"),
    (b"From - Tue Dec 01 10:00:00 2026\n" + EML.replace(b"\r\n", b"\n"), None, "m.eml",
     "message/rfc822"),
    (AAC, "audio/aac", "a.aac", "audio/aac"),
    (AAC, None, "a.aac", "audio/aac"),
])
def test_les_messages_et_l_aac_passent(data, declare, nom, attendu):
    assert media_store.type_de_fichier_projet(data, declare, nom) == attendu


# ── Office déclaré `application/zip` ────────────────────────────────────────────

@pytest.mark.parametrize("data,nom,attendu", [
    (VRAI_PPTX, "deck.pptx", PPTX),
    (VRAI_DOCX, "contrat.docx", DOCX),
    (VRAI_XLSX, "budget.xlsx", XLSX),
])
def test_un_office_declare_zip_est_juge_sur_ses_octets_et_admis(data, nom, attendu):
    """Des navigateurs et des outils déclarent un .pptx/.docx/.xlsx `application/zip` :
    l'extension propose le type, la structure du conteneur l'atteste."""
    assert media_store.type_de_fichier_projet(data, "application/zip", nom) == attendu


@pytest.mark.parametrize("data,nom", [
    (JAR_DEGUISE, "deck.pptx"),
    (VRAI_DOCX, "deck.pptx"),       # un docx nommé pptx
    (ZIP_AVEC_EXE, "budget.xlsx"),
])
def test_un_zip_declare_zip_qui_n_est_pas_le_format_du_nom_est_refuse(data, nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(data, "application/zip", nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_lien_signe_accepte_un_pptx_declare_zip(lien_signe, ecrits):
    r = lien_signe.put(f"/api/upload/{_jeton('deck.pptx')}", content=VRAI_PPTX,
                       headers={"Content-Type": "application/zip"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [PPTX]


def test_un_type_servi_neutre_n_est_jamais_retenu_par_type_servi():
    """La part « servis neutres » de la table ne contient que des types que `type_servi`
    ne retient pas : un ajout là reste servi en `application/octet-stream`."""
    retenus = (media_store._TEXTE_PASSIF | media_store._FAMILLE_ZIP
               | media_store._FAMILLE_OLE | media_store._FAMILLE_ISO)
    for ctype in media_store._SERVIS_NEUTRES:
        assert ctype not in retenus and ctype not in media_store._SERVIS_TELS_QUELS


@pytest.mark.parametrize("data,declare", [
    (MSG, "application/vnd.ms-outlook"),
    (EML, "message/rfc822"),
])
def test_un_message_est_servi_neutre_en_telechargement(data, declare):
    assert media_store.type_servi(data, declare) == media_store.TypeServi(
        "application/octet-stream", attachment=True)


def test_l_aac_est_servi_en_audio_aac_et_n_est_plus_pris_pour_du_mp3():
    assert media_store.type_servi(AAC, None) == media_store.TypeServi("audio/aac", False)
    assert media_store.type_servi(MP3, None).content_type == "audio/mpeg"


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


@pytest.mark.parametrize("nom,data,declare,attendu", [
    ("m.msg", MSG, "application/vnd.ms-outlook", "application/vnd.ms-outlook"),
    ("m.eml", EML, "message/rfc822", "message/rfc822"),
    ("a.aac", AAC, "audio/aac", "audio/aac"),
])
def test_tableau_de_bord_accepte_messages_et_aac(tableau_de_bord, ecrits, nom, data,
                                                 declare, attendu):
    r = tableau_de_bord.post("/api/me/projects/42/files",
                             files={"file": (nom, data, declare)},
                             headers={"Authorization": "Bearer u1"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [attendu]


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
    ("rapport.html", PDF, "application/pdf"),   # extension incohérente
    ("logo.svg", PNG, "image/png"),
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
    ("rapport.html", "application/pdf", PDF, "application/pdf"),  # extension incohérente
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


def test_deposer_fichier_projet_refuse_un_nom_incoherent(ecrits):
    target = {"kind": "project_file", "project_id": 42, "filename": "r.html"}
    with pytest.raises(ut.UploadError) as e:
        ut.deposer_fichier_projet("u1", target, PDF, "application/pdf")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert ecrits["objets"] == [] and ecrits["lignes"] == []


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
