"""Leexi — the paragraph transcript of ONE call, read in pages (`leexi_calls op='transcript'`).

`op='get'` serves `simple_transcript` whole, in one tool result. A hosted agent's runner
caps one result at about 40k characters, and a 45-minute call's paragraphs already weigh
~60k: past ~30 minutes, the END of the call was never read — and an agent that does not
see the end of a text does not know it is missing. Leexi's API has no paging, so the
paging is done here, on the call fetched whole.

A page is a run of WHOLE paragraphs, untouched (speaker, timestamps and whatever else
Leexi puts in them), whose serialized size stays under `max_chars`. The cursor is a
PARAGRAPH INDEX (`start`), not a character offset: it does not move when the caller
changes `max_chars` between two pages, and it reads as "paragraph 120 of 340".

The one exception: a single paragraph larger than `max_chars` cannot fit a page, so it is
CUT — its text served in pieces, page after page, each page saying which characters it
holds (`partial_paragraph`) and the cursor carrying the character offset to resume from
(`next_offset`). Cutting without that cursor would make the rest unreachable, which is
exactly the defect this op exists to remove.

Pure module (no `register()`): `tools/leexi.py` fetches the call and calls `page()`.
"""
from __future__ import annotations

import json
from typing import Any, Optional

MAX_CHARS_DEFAULT = 25_000
MAX_CHARS_MIN = 1_000
MAX_CHARS_MAX = 35_000

_HINT_SUITE = ("More remains: call again with op='transcript', call_uuid, start={start}{offset}. "
               "Read pages until next_start is null; never treat an unread page as having "
               "no content.")
_HINT_FIN = "Last page: the transcript is fully read ({n} paragraphs)."
_HINT_VIDE = ("This call has no paragraph transcript (`simple_transcript` missing or empty) — "
              "a call just imported may not be transcribed yet. The word-level transcript, "
              "when there is one, comes with op='get' with_word_transcript=True.")


def _taille(p: Any) -> int:
    """What a paragraph weighs once served, as an UPPER bound: the text channel may be
    re-emitted by `json.dumps` defaults (accents escaped, `é` = 6 characters), and the
    one-record-per-line middleware adds a newline after each record."""
    return len(json.dumps(p)) + 2


def _champ_texte(p: Any) -> Optional[str]:
    """The key of a paragraph's text: `text` when it is a string, else its longest string
    value (the shape is Leexi's; it is not rewritten here)."""
    if not isinstance(p, dict):
        return None
    if isinstance(p.get("text"), str):
        return "text"
    chaines = [(len(v), k) for k, v in p.items() if isinstance(v, str)]
    return max(chaines)[1] if chaines else None


def _texte(p: Any) -> Optional[str]:
    if isinstance(p, str):
        return p
    cle = _champ_texte(p)
    return p[cle] if cle else None


def _morceau(p: Any, debut: int, fin: int) -> Any:
    if isinstance(p, str):
        return p[debut:fin]
    cle = _champ_texte(p)
    return {**p, cle: p[cle][debut:fin]}


def _appel(payload: Any) -> dict:
    """The call itself, flat or under `{"data": {...}}` (both shapes come back)."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload if isinstance(payload, dict) else {}


def check_args(start: int, offset: int, max_chars: int) -> None:
    """The bounds that need no call: refused BEFORE Leexi is asked anything."""
    if not isinstance(start, int) or start < 0:
        raise ValueError(f"op='transcript': `start` is a paragraph index >= 0 (got {start!r}).")
    if not isinstance(offset, int) or offset < 0:
        raise ValueError(f"op='transcript': `offset` is a character offset >= 0 (got {offset!r}).")
    if not isinstance(max_chars, int) or not MAX_CHARS_MIN <= max_chars <= MAX_CHARS_MAX:
        raise ValueError(f"op='transcript': `max_chars` is between {MAX_CHARS_MIN} and "
                         f"{MAX_CHARS_MAX} (got {max_chars!r}; default {MAX_CHARS_DEFAULT}).")


def page(payload: Any, *, call_uuid: str, start: int = 0, offset: int = 0,
         max_chars: int = MAX_CHARS_DEFAULT) -> dict:
    """One page of the call's paragraph transcript, from paragraph `start` (and character
    `offset` of it, when resuming a cut paragraph). Raises `ValueError` on a cursor that
    points outside the transcript — an empty page there would read as "nothing more"."""
    check_args(start, offset, max_chars)
    appel = _appel(payload)
    paragraphes = appel.get("simple_transcript")
    if isinstance(paragraphes, str):
        paragraphes = [paragraphes] if paragraphes else []
    tete: dict = {"call_uuid": call_uuid}
    if appel.get("duration") is not None:
        tete["duration"] = appel["duration"]
    if not isinstance(paragraphes, list) or not paragraphes:
        return {**tete, "start": 0, "next_start": None, "total_paragraphs": 0,
                "total_chars": 0, "has_word_transcript": bool(appel.get("transcript")),
                "hint": _HINT_VIDE, "paragraphs": []}
    n = len(paragraphes)
    if start >= n:
        raise ValueError(f"op='transcript': `start`={start} is past the last paragraph "
                         f"(this call has {n}, indexes 0..{n - 1}).")
    if offset:
        texte = _texte(paragraphes[start])
        if texte is None or offset >= len(texte):
            raise ValueError(f"op='transcript': `offset`={offset} is outside paragraph {start} "
                             f"({len(texte or '')} characters of text). Pass back the "
                             "`next_offset` a page returned, or omit it.")

    servis: list = []
    partiel: Optional[dict] = None
    budget = max_chars
    i, off, suite_off = start, offset, 0
    while i < n:
        p = paragraphes[i]
        if off == 0 and _taille(p) <= budget:
            servis.append(p)
            budget -= _taille(p)
            i += 1
            continue
        if servis and off == 0:
            break                       # a whole paragraph that does not fit: next page
        texte = _texte(p)
        if texte is None:               # nothing to cut: served whole, and said
            servis.append(p)
            partiel = {"paragraph": i, "oversized": True, "chars": _taille(p)}
            i += 1
            break
        reste = _morceau(p, off, len(texte))
        if _taille(reste) <= budget:    # the end of a cut paragraph: then keep packing
            servis.append(reste)
            budget -= _taille(reste)
            partiel = {"paragraph": i, "from_char": off, "to_char": len(texte),
                       "text_chars": len(texte)}
            i, off = i + 1, 0
            continue
        bas, haut = 1, len(texte) - off  # the longest piece that fits (at least 1 char)
        while bas < haut:
            milieu = (bas + haut + 1) // 2
            if _taille(_morceau(p, off, off + milieu)) <= budget:
                bas = milieu
            else:
                haut = milieu - 1
        servis.append(_morceau(p, off, off + bas))
        partiel = {"paragraph": i, "from_char": off, "to_char": off + bas,
                   "text_chars": len(texte)}
        suite_off = off + bas
        break

    next_start = i if i < n else None
    out = {**tete, "start": start}
    if offset:
        out["offset"] = offset
    out["next_start"] = next_start
    if suite_off:
        out["next_offset"] = suite_off
    out["total_paragraphs"] = n
    out["total_chars"] = sum(_taille(p) for p in paragraphes)
    if partiel is not None:
        out["partial_paragraph"] = partiel
    out["hint"] = (_HINT_FIN.format(n=n) if next_start is None else _HINT_SUITE.format(
        start=next_start, offset=f", offset={suite_off}" if suite_off else ""))
    out["paragraphs"] = servis
    return out
