"""`UneFicheParLigneMiddleware` — une grosse liste se sert UNE FICHE PAR LIGNE.

Le canal texte sert le JSON sur une seule ligne. Tant qu'il reste dans le contexte du
modèle, c'est sans conséquence. Mais un client comme Claude Code RANGE un gros résultat
dans un fichier et ne le fait relire que par morceaux de LIGNES (`Read` avec
`offset`/`limit`, plafonné à 25 000 jetons par lecture) : un résultat d'une seule ligne
y est alors illisible, en entier comme par morceaux. Mesuré le 27/09/2026 sur le CLI
2.1.281 : une page rangée en une ligne de 61 350 jetons, refusée même avec `limit` ; la
même page, une fiche par ligne, lue à la ligne 900 sans difficulté.

Ce middleware réémet le canal texte d'un GROS résultat (≥ `SEUIL` caractères) dont une
liste de fiches porte l'essentiel : chaque fiche sur sa ligne. Seuls des retours à la
ligne s'ajoutent entre les fiches : le texte reste du JSON VALIDE, et un client qui le
parse ne voit aucune différence (hors longues chaînes, ci-dessous). Le canal STRUCTURÉ ne bouge pas.

**Fidèle à l'octet** : le texte n'est réécrit que s'il est EXACTEMENT la sérialisation,
par l'un des `_STYLES`, de ce qu'il porte — la forme compacte que sert un outil qui rend un
dict, ou `json.dumps` par défaut, celle que réémet la rédaction. La réécriture reprend ce
style : seuls les blancs entre les fiches changent. Un JSON brut rendu tel quel par un
outil (`str` : un fichier, un corps amont) n'est pas forcément l'un d'eux, et parsé puis
réécrit il s'altérerait : `1e5` → `100000.0`, clé en double perdue, et un `\\ud800`
échappé devenu surrogate seul, que la sérialisation MCP refuse. Il reste intact.

Ne s'applique qu'à, À TOUTE PROFONDEUR :
- une liste d'au moins deux fiches (dicts) pesant au moins `MORCEAU` caractères : une
  fiche par ligne (une petite liste — des facettes — reste sur sa ligne). Seuls des
  retours à la ligne s'ajoutent : le JSON parsé ne change pas.
- une chaîne de plus de `MORCEAU` caractères (une transcription, une page lue : 63k à
  130k caractères mesurés, signaux #2435/#2445/#2446/#2447), qui restait UNE ligne
  illisible : elle devient `{"_hint": INDICE_MORCEAUX, "_chunks": ["…", "…"]}`, un
  morceau par ligne, coupé de préférence sur un retour à la ligne ou une espace. Sans
  perte : la chaîne d'origine est `"".join(_chunks)` — et l'indice le dit au lecteur,
  qui ne connaît pas la clé `_chunks`. Ici le JSON parsé du canal TEXTE change de forme ; le canal
  STRUCTURÉ, lui, garde la chaîne entière.
Sous le seuil, rien ne change : un petit résultat reste dans le contexte, et chaque
retour à la ligne y coûterait un jeton pour rien.

**Place dans la chaîne** : juste sous `MarkdownBody`, donc plus EXTERNE que tout ce qui
réémet le canal texte en JSON compact (l'écho de compte, la rédaction) — plus interne,
l'un d'eux rétablirait la ligne unique. Il lit le texte APRÈS la rédaction : un champ
rédigé ne revient pas.
"""
from __future__ import annotations

import asyncio
import json

from fastmcp.server.middleware import Middleware
from fastmcp.tools import ToolResult
from mcp.types import TextContent

# Sous ce seuil, le résultat reste dans le contexte du modèle : rien à relire.
SEUIL = 20_000
# Au-delà, le calcul (parse, contrôle, réécriture : ~40 ms par Mo) quitte la boucle.
SEUIL_THREAD = 1_000_000
# Une chaîne plus longue se sert en morceaux de cette taille, un par ligne (#2435).
MORCEAU = 8_000
CLE_MORCEAUX = "_chunks"
CLE_INDICE = "_hint"
INDICE_MORCEAUX = "long string split into chunks, one per line: concatenate _chunks in order"


# Les sérialisations que la chaîne sert : compacte (fastmcp, `MarkdownBody`) et
# `json.dumps` par défaut (`redaction.rebuild_result`).
_STYLES = (
    {"ensure_ascii": False, "separators": (",", ":")},
    {"ensure_ascii": True, "separators": (", ", ": ")},
)


def _fiches(valeur) -> bool:
    return isinstance(valeur, list) and len(valeur) >= 2 and all(isinstance(x, dict) for x in valeur)


def _decoupe(s: str, taille: int) -> list[str]:
    """`s` en morceaux d'au plus `taille` caractères, coupés de préférence après un
    retour à la ligne ou une espace du dernier quart. `"".join(...) == s`."""
    morceaux, i = [], 0
    while len(s) - i > taille:
        fin, bas = i + taille, i + taille * 3 // 4
        coupe = s.rfind("\n", bas, fin)
        if coupe < 0:
            coupe = s.rfind(" ", bas, fin)
        if coupe >= 0:
            fin = coupe + 1
        morceaux.append(s[i:fin])
        i = fin
    morceaux.append(s[i:])
    return morceaux


def rendu(texte: str) -> str | None:
    """Le texte une fiche par ligne (et les longues chaînes en morceaux), ou `None`
    s'il n'y a rien à faire."""
    if len(texte) < SEUIL:
        return None
    try:
        charge = json.loads(texte)
    except ValueError:
        return None
    if not isinstance(charge, (dict, list, str)):
        return None
    style = next((st for st in _STYLES if json.dumps(charge, **st) == texte), None)
    if style is None:
        return None  # pas une sérialisation de la chaîne : réécrire l'altérerait
    virgule, deux_points = style["separators"]

    def ser(valeur) -> str:
        return json.dumps(valeur, **style)

    # Reconstruit le texte de bas en haut : sans morceau ni fiche dépliée, il est
    # IDENTIQUE à `ser(charge)` (mêmes séparateurs, mêmes feuilles) — donc rien n'est
    # sérialisé deux fois, à aucune profondeur.
    def emet(valeur) -> str:
        if isinstance(valeur, str):
            servie = ser(valeur)
            if len(servie) <= MORCEAU:
                return servie
            # La LIGNE se mesure sérialisée : échappée (`ensure_ascii`), une lettre
            # accentuée en pèse 6 — la taille d'un morceau suit ce rapport.
            taille = max(1, len(valeur) * MORCEAU // len(servie))
            return ("{" + ser(CLE_INDICE) + deux_points + ser(INDICE_MORCEAUX) + virgule
                    + ser(CLE_MORCEAUX) + deux_points + "[\n"
                    + ",\n".join(ser(m) for m in _decoupe(valeur, taille)) + "\n]}")
        if isinstance(valeur, dict):
            return "{" + virgule.join(
                ser(c) + deux_points + emet(v) for c, v in valeur.items()) + "}"
        if isinstance(valeur, list):
            elements = [emet(v) for v in valeur]
            if _fiches(valeur) and sum(map(len, elements)) >= MORCEAU:
                return "[\n" + ",\n".join(elements) + "\n]"
            return "[" + virgule.join(elements) + "]"
        return ser(valeur)

    sortie = emet(charge)
    return None if sortie == texte else sortie


class UneFicheParLigneMiddleware(Middleware):
    """Sert une grosse liste de fiches une fiche par ligne. Cf. le module."""

    async def on_call_tool(self, context, call_next):
        result = await call_next(context)
        if getattr(result, "is_error", False):
            return result
        contenu = getattr(result, "content", None) or []
        if len(contenu) != 1 or not isinstance(contenu[0], TextContent):
            return result
        brut = contenu[0].text
        texte = await asyncio.to_thread(rendu, brut) if len(brut) >= SEUIL_THREAD else rendu(brut)
        if texte is None:
            return result
        return ToolResult(
            content=[TextContent(type="text", text=texte)],
            structured_content=getattr(result, "structured_content", None),
            meta=getattr(result, "meta", None),
        )
