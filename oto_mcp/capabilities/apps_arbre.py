"""Apps en plusieurs fichiers : l'ARBRE d'une app et son assemblage (`docs/apps.md`
§ Une app en plusieurs fichiers).

Une grosse app tient dans un seul HTML jusqu'au plafond (`MAX_HTML`), et chaque
écriture en gardait une copie entière dans l'historique. Ici, une app peut être un
ARBRE : une liste ORDONNÉE de fichiers texte `(chemin, contenu)`. Le serveur
l'ASSEMBLE en un seul HTML, celui que le cadre d'aujourd'hui sert ; rien ne change à
l'ouverture, ni pour le front.

**L'assemblage est une concaténation ordonnée, octet pour octet** : le HTML servi est
`"".join(contenus)` dans l'ordre de l'arbre — aucun gabarit, aucune balise ajoutée,
aucun marqueur d'inclusion. Un fichier est donc une TRANCHE du HTML : il peut commencer
au milieu d'un `<script>` ouvert par le fichier d'avant (un `.js` qui ne porte que le
corps d'un onglet). L'extension n'est qu'une indication pour qui le lit. C'est ce qui
rend le découpage d'une app existante exact par construction (`decouper` puis
`assembler` rend le texte de départ) et qui garde, sur le HTML assemblé, chaque crochet
d'aujourd'hui : lecture du manifeste, sections par rôle, registre d'images, prêt.

**Une ligne se coupe sur `"\\n"` seul**, comme `apps_source` les compte — jamais
`splitlines()`, qui coupe aussi sur `\\r`, U+2028 et d'autres, présents dans du JS
minifié.

**Bornes** : `MAX_FICHIER` caractères par fichier, `MAX_FICHIERS` fichiers, un chemin
relatif simple (segments `[A-Za-z0-9_][A-Za-z0-9._-]*`, au plus `MAX_PROFONDEUR`
segments et `MAX_CHEMIN` caractères, une extension de `EXTENSIONS`, unique sans tenir
compte de la casse), et le HTML ASSEMBLÉ sous le plafond de l'app (`max_html`, donné
par l'appelant).

Module PUR : ni base, ni droits. Chaque geste prend un arbre et rend un arbre neuf ;
l'écriture passe par le même chemin qu'un `patch` (`capabilities/apps.py`).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Optional

from .remplacements import MAX_EDITS, RemplacementRefuse, appliquer

#: Un fichier, au plus (caractères) : de quoi porter un onglet entier, assez peu pour
#: qu'une app d'un million de caractères se découpe en morceaux qu'un agent relit.
MAX_FICHIER = 500_000
#: Les fichiers d'une app, au plus.
MAX_FICHIERS = 200
MAX_CHEMIN = 200
MAX_PROFONDEUR = 6
EXTENSIONS = frozenset({"html", "htm", "css", "js", "mjs", "json", "svg", "txt", "md"})
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")

Arbre = list[tuple[str, str]]


class ArbreRefuse(ValueError):
    """Le geste ne s'applique pas : `code` le nomme, `str(e)` le dit à l'agent."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _refus(code: str, message: str) -> ArbreRefuse:
    return ArbreRefuse(code, message + " Nothing was written.")


def valider_chemin(chemin: Any) -> str:
    if not isinstance(chemin, str) or not chemin:
        raise _refus("invalid_path", "`path` is required: a relative file path like "
                     "`tabs/seo.js`.")
    segments = chemin.split("/")
    ext = chemin.rsplit(".", 1)[-1].lower() if "." in segments[-1] else ""
    if (len(chemin) > MAX_CHEMIN or len(segments) > MAX_PROFONDEUR
            or not all(_SEGMENT.fullmatch(s) for s in segments) or ext not in EXTENSIONS):
        raise _refus("invalid_path", (
            f"`{chemin[:MAX_CHEMIN]}` isn't a valid file path: relative, at most "
            f"{MAX_PROFONDEUR} parts and {MAX_CHEMIN} characters, each part made of "
            "letters, digits, `_`, `-` and `.` (not starting with `.` or `-`), ending in "
            f"one of .{', .'.join(sorted(EXTENSIONS))}."))
    return chemin


def valider(fichiers: Arbre, *, max_html: int) -> str:
    """Juge l'arbre entier et rend le HTML assemblé : chemins, unicité (casse ignorée),
    nombre, taille de chaque fichier et du tout."""
    if not fichiers:
        raise _refus("empty_tree", "An app keeps at least one file.")
    if len(fichiers) > MAX_FICHIERS:
        raise _refus("too_many_files", f"An app has at most {MAX_FICHIERS} files.")
    vus: set[str] = set()
    for chemin, contenu in fichiers:
        valider_chemin(chemin)
        if chemin.lower() in vus:
            raise _refus("duplicate_path", f"Two files are named `{chemin}` (case ignored).")
        vus.add(chemin.lower())
        if not isinstance(contenu, str):
            raise _refus("invalid_file", f"`{chemin}`: a file's content is text.")
        if len(contenu) > MAX_FICHIER:
            raise _refus("file_too_large", f"`{chemin}` has {len(contenu)} characters: a "
                         f"file is at most {MAX_FICHIER}. Split it in two.")
    html = assembler(fichiers)
    if len(html) > max_html:
        raise _refus("html_too_large", f"Assembled, the app would have {len(html)} "
                     f"characters: an app's HTML is at most {max_html}.")
    return html


def assembler(fichiers: Arbre) -> str:
    """Le HTML servi : les contenus, dans l'ordre de l'arbre, bout à bout."""
    return "".join(contenu for _, contenu in fichiers)


def empreinte_blob(contenu: str) -> str:
    return hashlib.sha256(contenu.encode("utf-8")).hexdigest()


def empreinte_arbre(entrees: list[tuple[str, str]]) -> str:
    """L'empreinte d'un arbre : ses chemins, dans l'ordre, et l'empreinte de chaque
    contenu (`entrees` = `(chemin, empreinte_blob)`)."""
    h = hashlib.sha256()
    for chemin, blob in entrees:
        h.update(chemin.encode("utf-8") + b"\x00" + blob.encode("ascii") + b"\n")
    return h.hexdigest()


def resume(fichiers: Arbre) -> list[dict]:
    """Ce que `op=files` rend : chaque fichier, dans l'ordre, et la ligne du HTML
    assemblé où il commence (comme `op=source` la numérote)."""
    out, ligne = [], 1
    for chemin, contenu in fichiers:
        out.append({"path": chemin, "chars": len(contenu), "lines": contenu.count("\n") + 1,
                    "starts_at_line": ligne, "sha256": empreinte_blob(contenu)[:12]})
        ligne += contenu.count("\n")
    return out


def _index(fichiers: Arbre, chemin: str) -> int:
    for i, (c, _) in enumerate(fichiers):
        if c == chemin:
            return i
    raise _refus("unknown_file", f"This app has no file `{chemin}` (op=files lists them).")


# ── Découper une app d'un seul fichier, et l'inverse ───────────────────────────

def _debuts_de_lignes(html: str) -> list[int]:
    """La position où commence chaque ligne (coupée sur `\\n` seul)."""
    debuts, p = [0], html.find("\n")
    while p >= 0:
        debuts.append(p + 1)
        p = html.find("\n", p + 1)
    return debuts


def decouper(html: str, parts: Any, *, max_html: int) -> Arbre:
    """L'arbre d'un HTML coupé aux lignes données : `parts` = `[{path, from_line}]`, le
    premier à la ligne 1, en ordre strictement croissant ; chaque fichier porte ses
    lignes, fin de ligne comprise. `assembler` rend `html` à l'octet près."""
    if not isinstance(parts, list) or not parts:
        raise _refus("invalid_parts", "`parts` is a non-empty list of {path, from_line}.")
    debuts = _debuts_de_lignes(html)
    coupes: list[tuple[str, int]] = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict) or set(p) - {"path", "from_line"} \
                or not isinstance(p.get("from_line"), int) or isinstance(p.get("from_line"), bool):
            raise _refus("invalid_parts", f"parts[{i}] must be {{\"path\": str, "
                         "\"from_line\": int}.")
        ligne = p["from_line"]
        precedente = coupes[-1][1] if coupes else 0
        if (i == 0 and ligne != 1) or (i > 0 and ligne <= precedente) or ligne > len(debuts):
            raise _refus("invalid_parts", f"parts[{i}].from_line must be "
                         + ("1" if i == 0 else f"greater than {precedente} and at most "
                            f"{len(debuts)}") + ": parts start in order, at line 1.")
        coupes.append((p.get("path"), ligne))
    fichiers = []
    for i, (chemin, ligne) in enumerate(coupes):
        a = debuts[ligne - 1]
        b = debuts[coupes[i + 1][1] - 1] if i + 1 < len(coupes) else len(html)
        fichiers.append((chemin, html[a:b]))
    valider(fichiers, max_html=max_html)
    return fichiers


_OUVRE = re.compile(r"<(script|style)\b", re.I)
_FERME = {"script": re.compile(r"</script\s*>", re.I), "style": re.compile(r"</style\s*>", re.I)}


def decoupe_auto(html: str) -> list[dict]:
    """Les `parts` d'un découpage sans consigne : une coupe avant chaque ligne qui ouvre
    un `<style>` ou un `<script>`, et après la ligne qui le ferme — le balisage, chaque
    feuille et chaque script dans leur fichier. Ni plus fin ni plus malin : pour couper
    un gros script par onglet, l'agent donne ses `parts`."""
    lignes = html.split("\n")
    coupes, sorte, i = [(1, "markup")], None, 0
    while i < len(lignes):
        if sorte is None:
            m = _OUVRE.search(lignes[i])
            if m:
                sorte = m.group(1).lower()
                if coupes[-1][0] != i + 1:
                    coupes.append((i + 1, sorte))
                else:
                    coupes[-1] = (i + 1, sorte)
                # Ouvert et fermé sur la même ligne : un fichier d'une ligne.
                if _FERME[sorte].search(lignes[i], m.end()):
                    sorte = None
                    if i + 2 <= len(lignes):
                        coupes.append((i + 2, "markup"))
        elif _FERME[sorte].search(lignes[i]):
            sorte = None
            if i + 2 <= len(lignes):
                coupes.append((i + 2, "markup"))
        i += 1
    if len(coupes) > 1 and coupes[-1][0] > len(lignes):
        coupes.pop()
    ext = {"markup": "html", "style": "css", "script": "js"}
    return [{"path": f"{n + 1:03d}-{s}.{ext[s]}", "from_line": ligne}
            for n, (ligne, s) in enumerate(coupes)][:MAX_FICHIERS]


# ── Les gestes sur l'arbre ─────────────────────────────────────────────────────

def _place(fichiers: Arbre, after: Optional[str], before: Optional[str]) -> Optional[int]:
    if after is not None and before is not None:
        raise _refus("invalid_position", "Give `after` or `before`, not both.")
    if after is not None:
        return _index(fichiers, after) + 1
    if before is not None:
        return _index(fichiers, before)
    return None


def poser(fichiers: Arbre, chemin: str, contenu: Any, *, after: Optional[str] = None,
          before: Optional[str] = None, max_html: int) -> tuple[Arbre, bool]:
    """`op=put_source` : remplace le contenu d'un fichier, ou en crée un — placé après
    `after`, avant `before`, sinon en dernier. Rend l'arbre et s'il est né."""
    valider_chemin(chemin)
    if not isinstance(contenu, str):
        raise _refus("invalid_file", "`content` is the file's text.")
    out = list(fichiers)
    existant = next((i for i, (c, _) in enumerate(out) if c == chemin), None)
    if existant is not None:
        if after is not None or before is not None:
            raise _refus("invalid_position", f"`{chemin}` exists: its place stays. Move it "
                         "with op=move_source.")
        if out[existant][1] == contenu:
            raise _refus("no_change", f"`{chemin}` already has exactly this content.")
        out[existant] = (chemin, contenu)
    else:
        i = _place(out, after, before)
        out.insert(len(out) if i is None else i, (chemin, contenu))
    valider(out, max_html=max_html)
    return out, existant is None


def retirer(fichiers: Arbre, chemin: str, *, max_html: int) -> Arbre:
    """`op=delete_source` : retire le fichier — et ce qu'il portait du HTML assemblé."""
    out = list(fichiers)
    del out[_index(out, chemin)]
    valider(out, max_html=max_html)
    return out


def deplacer(fichiers: Arbre, chemin: str, *, new_path: Optional[str] = None,
             after: Optional[str] = None, before: Optional[str] = None,
             max_html: int) -> Arbre:
    """`op=move_source` : renomme le fichier et/ou change sa place dans l'ordre (donc
    dans le HTML assemblé)."""
    if new_path is None and after is None and before is None:
        raise _refus("invalid_move", "Give `new_path`, or `after` / `before`, or both.")
    out = list(fichiers)
    i = _index(out, chemin)
    _, contenu = out.pop(i)
    nom = valider_chemin(new_path) if new_path is not None else chemin
    if after == chemin or before == chemin:
        raise _refus("invalid_position", "A file isn't placed relative to itself.")
    j = _place(out, after, before)
    out.insert(i if j is None else j, (nom, contenu))
    if out == list(fichiers):
        raise _refus("no_change", "This leaves the files exactly as they were.")
    valider(out, max_html=max_html)
    return out


def _remplacements(edits: Any) -> None:
    if not isinstance(edits, list) or not edits:
        raise RemplacementRefuse("`edits` is a non-empty list of {find, replace}.")
    if len(edits) > MAX_EDITS:
        raise RemplacementRefuse(f"At most {MAX_EDITS} edits per call.")


def patcher_fichier(fichiers: Arbre, chemin: str, edits: Any, *,
                    max_html: int) -> tuple[Arbre, int]:
    """`op=patch` avec `path` : les remplacements dans CE fichier seul (`find` unique
    dans le fichier)."""
    out = list(fichiers)
    i = _index(out, chemin)
    texte, n = appliquer(out[i][1], edits, max_len=MAX_FICHIER)
    out[i] = (chemin, texte)
    valider(out, max_html=max_html)
    return out, n


def _bornes(fichiers: Arbre) -> list[tuple[int, int]]:
    bornes, p = [], 0
    for _, contenu in fichiers:
        bornes.append((p, p + len(contenu)))
        p += len(contenu)
    return bornes


def patcher_assemble(fichiers: Arbre, edits: Any, *, max_html: int) -> tuple[Arbre, int]:
    """`op=patch` SANS `path` sur une app en plusieurs fichiers : les mêmes règles que sur
    le HTML d'un seul tenant (`remplacements.appliquer` : exact, unique sauf `all`,
    dans l'ordre, tout ou rien), jugées sur le HTML ASSEMBLÉ — puis chaque occurrence
    est rendue au fichier qui la porte. Une occurrence à cheval sur deux fichiers est
    refusée : l'agent la coupe en deux edits, ou passe `path`."""
    _remplacements(edits)
    out, faits = list(fichiers), 0
    depart = assembler(out)
    for k, e in enumerate(edits):
        texte = assembler(out)
        # Le jugement d'un edit (forme, absent, ambigu, taille) est celui d'un HTML d'un
        # seul tenant, mot pour mot : l'agent n'a pas à savoir que l'app est découpée.
        try:
            appliquer(texte, [e], max_len=max_html)
        except RemplacementRefuse as r:
            if "leave the text exactly as it was" in str(r):
                raise RemplacementRefuse(f"edits[{k}].replace is the same as its find: it "
                                         "changes nothing. Nothing was written.") from None
            raise RemplacementRefuse(str(r).replace("edits[0]", f"edits[{k}]")) from None
        find, replace = e["find"], e["replace"]
        positions, p = [], texte.find(find)
        while p >= 0:
            positions.append(p)
            p = texte.find(find, p + len(find))
        bornes = _bornes(out)
        par_fichier: dict[int, list[int]] = {}
        for p in positions:
            i = next(j for j, (a, b) in enumerate(bornes) if a <= p < b)
            if p + len(find) > bornes[i][1]:
                suivant = next(j for j, (a, b) in enumerate(bornes)
                               if a < p + len(find) <= b)
                raise RemplacementRefuse(
                    f"edits[{k}].find runs across two files (`{out[i][0]}` into "
                    f"`{out[suivant][0]}`): split it into one edit per file, or pass `path`. "
                    "Nothing was written.")
            par_fichier.setdefault(i, []).append(p - bornes[i][0])
        for i, locales in par_fichier.items():
            chemin, contenu = out[i]
            for p in reversed(locales):
                contenu = contenu[:p] + replace + contenu[p + len(find):]
            out[i] = (chemin, contenu)
        faits += len(positions)
    if assembler(out) == depart:
        raise RemplacementRefuse("These edits leave the text exactly as it was: nothing to "
                                 "save. Nothing was written.")
    valider(out, max_html=max_html)
    return out, faits
