"""`capabilities/apps_arbre` — une app en plusieurs fichiers, sans base : l'assemblage
octet pour octet, le découpage aller-retour (gros texte synthétique compris), les
gestes sur l'arbre, le patch sur le HTML assemblé rendu au bon fichier, et les bornes."""
from __future__ import annotations

import hashlib
import random

import pytest

from oto_mcp.capabilities import apps_arbre as T
from oto_mcp.capabilities.remplacements import RemplacementRefuse

MAX = 1_000_000


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _gros_html(cible: int = 950_000) -> str:
    """Un HTML synthétique d'environ un million de caractères, comme une grosse app : une
    tête, des feuilles, un très gros script fait de blocs par onglet, des fins de ligne
    variées dans les chaînes (`\\r`, U+2028) que `splitlines()` couperait à tort."""
    rnd = random.Random(7)
    tete = "<!doctype html>\n<html><head>\n<meta charset=\"utf-8\">\n"
    feuilles = "".join(f"<style>\n.t{i} {{ color: #{i:06x}; }}\n</style>\n" for i in range(9))
    pied = "</script>\n</head><body><div id=\"app\"></div></body></html>\n"
    lignes_par_onglet = 200
    while True:
        blocs = []
        for onglet in range(12):
            corps = "\n".join(
                f"  const v{onglet}_{j} = {rnd.randint(0, 10**9)}; // é\u2028\r ligne {j}"
                for j in range(lignes_par_onglet))
            blocs.append(f"(function () {{ // onglet {onglet}\n{corps}\n}})();\n")
        html = tete + feuilles + "<script>\nconst T = {};\n" + "".join(blocs) + pied
        if len(html) >= cible:
            return html
        lignes_par_onglet = int(lignes_par_onglet * cible / len(html)) + 1


def test_decouper_puis_assembler_rend_le_meme_html_a_l_octet():
    html = "<p>a</p>\n<script>\nx = 1;\n</script>\nfin"
    arbre = T.decouper(html, [{"path": "a.html", "from_line": 1},
                              {"path": "b.js", "from_line": 3},
                              {"path": "c.html", "from_line": 4}], max_html=MAX)
    assert [c for _, c in arbre] == ["<p>a</p>\n<script>\n", "x = 1;\n", "</script>\nfin"]
    assert T.assembler(arbre) == html


def test_aller_retour_sur_un_gros_html_par_empreinte():
    html = _gros_html()
    assert 950_000 <= len(html) <= MAX
    # Sans consigne, le gros script resterait d'un bloc, plus gros qu'un fichier : refusé,
    # rien d'écrit — l'agent donne ses coupes.
    with pytest.raises(T.ArbreRefuse) as e:
        T.decouper(html, T.decoupe_auto(html), max_html=MAX)
    assert e.value.code == "file_too_large"
    # Des coupes à la main, au milieu du gros script (un fichier par onglet).
    lignes = html.split("\n")
    debuts = [i + 1 for i, l in enumerate(lignes) if l.startswith("(function () { // onglet")]
    a_la_main = [{"path": "head.html", "from_line": 1}] + [
        {"path": f"tabs/onglet-{n}.js", "from_line": d} for n, d in enumerate(debuts)]
    a_la_main.append({"path": "foot.html", "from_line": len(lignes) - 2})
    arbre = T.decouper(html, a_la_main, max_html=MAX)
    assert len(arbre) == 14 and arbre[-1][1].startswith("</script>")
    assert _sha(T.assembler(arbre)) == _sha(html)
    assert arbre[1][1].startswith("(function () { // onglet 0")


def test_aller_retour_automatique_par_empreinte():
    html = _gros_html(200_000)
    arbre = T.decouper(html, T.decoupe_auto(html), max_html=MAX)
    assert len(arbre) == 12
    assert _sha(T.assembler(arbre)) == _sha(html)


def test_les_lignes_se_coupent_sur_le_saut_de_ligne_seul():
    html = "a\rb\u2028c\nd"
    arbre = T.decouper(html, [{"path": "a.js", "from_line": 1},
                              {"path": "b.js", "from_line": 2}], max_html=MAX)
    assert arbre == [("a.js", "a\rb\u2028c\n"), ("b.js", "d")]


def test_decoupe_auto_isole_feuilles_et_scripts():
    html = "<html>\n<style>\n.a{}\n</style>\n<body>\n<script>x()</script>\n</body>"
    parts = T.decoupe_auto(html)
    assert [p["path"] for p in parts] == ["001-markup.html", "002-style.css", "003-markup.html",
                                          "004-script.js", "005-markup.html"]
    arbre = T.decouper(html, parts, max_html=MAX)
    assert arbre[1][1] == "<style>\n.a{}\n</style>\n"
    assert T.assembler(arbre) == html


@pytest.mark.parametrize("parts", [
    [{"path": "a.html", "from_line": 2}],
    [{"path": "a.html", "from_line": 1}, {"path": "b.js", "from_line": 1}],
    [{"path": "a.html", "from_line": 1}, {"path": "b.js", "from_line": 99}],
    [{"path": "a.html", "from_line": 1, "extra": 1}],
    [],
])
def test_des_parts_mal_formees_sont_refusees(parts):
    with pytest.raises(T.ArbreRefuse) as e:
        T.decouper("a\nb\nc", parts, max_html=MAX)
    assert e.value.code in ("invalid_parts", "empty_tree")


@pytest.mark.parametrize("chemin", ["../a.js", "/a.js", "a", "a.exe", ".env.js", "a//b.js",
                                    "-x.js", "a/b/c/d/e/f/g.js", "x" * 300 + ".js", ""])
def test_un_chemin_hors_forme_est_refuse(chemin):
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider_chemin(chemin)
    assert e.value.code == "invalid_path"


def test_bornes_fichier_nombre_unicite_et_assemblage():
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider([("a.js", "x" * (T.MAX_FICHIER + 1))], max_html=10**7)
    assert e.value.code == "file_too_large"
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider([(f"f{i}.js", "x") for i in range(T.MAX_FICHIERS + 1)], max_html=MAX)
    assert e.value.code == "too_many_files"
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider([("A.js", "x"), ("a.js", "y")], max_html=MAX)
    assert e.value.code == "duplicate_path"
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider([("a.js", "x" * 600), ("b.js", "y" * 600)], max_html=1000)
    assert e.value.code == "html_too_large"
    with pytest.raises(T.ArbreRefuse) as e:
        T.valider([], max_html=MAX)
    assert e.value.code == "empty_tree"


ARBRE = [("head.html", "<html><script>\n"), ("tabs/seo.js", "seo();\nshared();\n"),
         ("tabs/x.js", "x();\nshared();\n"), ("foot.html", "</script></html>")]


def test_poser_remplace_ou_cree_a_sa_place():
    out, ne = T.poser(ARBRE, "tabs/seo.js", "seo2();\n", max_html=MAX)
    assert not ne and out[1] == ("tabs/seo.js", "seo2();\n")
    out, ne = T.poser(ARBRE, "tabs/g2.js", "g2();\n", after="tabs/x.js", max_html=MAX)
    assert ne and [p for p, _ in out][3] == "tabs/g2.js"
    out, _ = T.poser(ARBRE, "tabs/a.js", "a();\n", before="head.html", max_html=MAX)
    assert out[0][0] == "tabs/a.js"
    out, _ = T.poser(ARBRE, "z.txt", "z", max_html=MAX)
    assert out[-1] == ("z.txt", "z")
    for kw, code in (({"content": "seo();\nshared();\n"}, "no_change"),
                     ({"content": "y", "after": "head.html"}, "invalid_position")):
        with pytest.raises(T.ArbreRefuse) as e:
            T.poser(ARBRE, "tabs/seo.js", kw["content"], after=kw.get("after"), max_html=MAX)
        assert e.value.code == code
    with pytest.raises(T.ArbreRefuse) as e:
        T.poser(ARBRE, "n.js", "n", after="nope.js", max_html=MAX)
    assert e.value.code == "unknown_file"


def test_retirer_et_deplacer():
    out = T.retirer(ARBRE, "tabs/x.js", max_html=MAX)
    assert T.assembler(out) == "<html><script>\nseo();\nshared();\n</script></html>"
    with pytest.raises(T.ArbreRefuse) as e:
        T.retirer([("a.js", "x")], "a.js", max_html=MAX)
    assert e.value.code == "empty_tree"
    out = T.deplacer(ARBRE, "tabs/x.js", new_path="tabs/twitter.js", max_html=MAX)
    assert [p for p, _ in out][2] == "tabs/twitter.js" and T.assembler(out) == T.assembler(ARBRE)
    out = T.deplacer(ARBRE, "tabs/x.js", before="tabs/seo.js", max_html=MAX)
    assert [p for p, _ in out] == ["head.html", "tabs/x.js", "tabs/seo.js", "foot.html"]
    for kw, code in (({}, "invalid_move"), ({"after": "tabs/x.js"}, "invalid_position"),
                     ({"new_path": "head.html"}, "duplicate_path"),
                     ({"after": "head.html"}, "no_change")):
        with pytest.raises(T.ArbreRefuse) as e:
            T.deplacer(ARBRE, "tabs/x.js" if code != "no_change" else "tabs/seo.js",
                       max_html=MAX, **kw)
        assert e.value.code == code


def test_patch_avec_chemin_ne_touche_que_ce_fichier():
    out, n = T.patcher_fichier(ARBRE, "tabs/x.js", [{"find": "shared();", "replace": "s2();"}],
                               max_html=MAX)
    assert n == 1 and out[2][1] == "x();\ns2();\n" and out[1] == ARBRE[1]
    with pytest.raises(T.ArbreRefuse) as e:
        T.patcher_fichier(ARBRE, "nope.js", [{"find": "a", "replace": "b"}], max_html=MAX)
    assert e.value.code == "unknown_file"


def test_patch_sans_chemin_juge_l_assemble_et_rend_chaque_occurrence_a_son_fichier():
    # `shared();` est dans deux fichiers : ambigu, comme sur un HTML d'un seul tenant.
    with pytest.raises(RemplacementRefuse) as e:
        T.patcher_assemble(ARBRE, [{"find": "shared();", "replace": "s();"}], max_html=MAX)
    assert "appears 2 times" in str(e.value)
    out, n = T.patcher_assemble(ARBRE, [{"find": "shared();", "replace": "s();", "all": True},
                                        {"find": "x();", "replace": "xx();"}], max_html=MAX)
    assert n == 3
    assert out[1][1] == "seo();\ns();\n" and out[2][1] == "xx();\ns();\n"
    assert T.assembler(out) == T.assembler(ARBRE).replace("shared();", "s();").replace(
        "x();", "xx();")


def test_patch_sans_chemin_a_cheval_sur_deux_fichiers_est_refuse():
    with pytest.raises(RemplacementRefuse) as e:
        T.patcher_assemble(ARBRE, [{"find": "<script>\nseo", "replace": "<script>\nSEO"}],
                           max_html=MAX)
    assert "runs across two files" in str(e.value) and "head.html" in str(e.value)


def test_patch_sans_chemin_garde_les_refus_d_un_seul_tenant():
    for edits, mot in (([{"find": "absent", "replace": "b"}], "isn't in the current text"),
                       ([{"find": "seo", "replace": "seo"}], "same as its find"),
                       ([{"find": "seo();", "replace": "Q"}, {"find": "Q", "replace": "seo();"}],
                        "exactly as it was")):
        with pytest.raises(RemplacementRefuse) as e:
            T.patcher_assemble(ARBRE, edits, max_html=MAX)
        assert mot in str(e.value)
    with pytest.raises(RemplacementRefuse) as e:
        T.patcher_assemble(ARBRE, [{"find": "seo();", "replace": "y" * 2000}], max_html=100)
    assert "longer than 100" in str(e.value)


def test_resume_dit_ou_commence_chaque_fichier():
    r = T.resume(ARBRE)
    assert [(f["path"], f["starts_at_line"]) for f in r] == [
        ("head.html", 1), ("tabs/seo.js", 2), ("tabs/x.js", 4), ("foot.html", 6)]
    assert "".join(c for _, c in ARBRE).split("\n")[3] == "x();"
