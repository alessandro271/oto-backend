"""`leexi_calls op='transcript'` — the paragraph transcript of one call, read in pages.

`op='get'` serves `simple_transcript` in ONE result; a hosted agent's runner caps a result
at ~40k characters, so past ~30 minutes of call the END was never read. These tests hold
what the paging promises: read page after page until `next_start` is null, every
paragraph comes back exactly once, in order, and no page outgrows `max_chars` — including
when one paragraph alone is larger than a page.

Same pattern as `test_github_leexi_productlane.py` (a fake oto-core client, the tool
called through `Tool.run`); kept apart because that file is already past 500 lines.
"""
import asyncio
import json
from unittest.mock import patch

import pytest

from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import leexi_transcript as T


@pytest.fixture(autouse=True)
def _fake_creds(monkeypatch):
    monkeypatch.setattr("oto_mcp.access.resolve_credential_fields",
                        lambda provider, account=None: {"key_id": "id", "key_secret": "s"})


class _Fake:
    def __init__(self, retour):
        self.calls = []
        self._retour = retour

    def __getattr__(self, name):
        def _call(*a, **kw):
            self.calls.append((name, a, kw))
            return self._retour
        return _call


def _call(fake, **kw):
    from fastmcp import FastMCP
    from oto_mcp.tools import leexi

    with patch("oto.tools.leexi.client.LeexiClient", return_value=fake):
        m = FastMCP("t")
        leexi.register(m)
        tool = asyncio.run(m.get_tool("leexi_calls"))
        res = asyncio.run(tool.run({"op": "transcript", **kw}))
    contenu = getattr(res, "structured_content", None)
    return contenu if contenu is not None else res


def _paragraphes(n: int) -> list[dict]:
    """A long call: two speakers, timestamps, accents, uneven paragraph lengths."""
    return [{"speaker": i % 2, "start": round(i * 6.5, 1), "end": round(i * 6.5 + 6, 1),
             "text": f"Paragraphe {i} — réponse détaillée sur l'échéance. " * (1 + i % 9)}
            for i in range(n)]


def _poids(page: dict) -> int:
    return sum(len(json.dumps(p)) + 2 for p in page["paragraphs"])


def _tout_lire(fake, **kw) -> list[dict]:
    pages, start, offset = [], 0, 0
    while True:
        args = {"call_uuid": "c-1", "start": start, **kw}
        if offset:
            args["offset"] = offset
        page = _call(fake, **args)
        pages.append(page)
        if page["next_start"] is None:
            return pages
        assert (page["next_start"], page.get("next_offset", 0)) > (start, offset), \
            "the cursor always moves forward"
        start, offset = page["next_start"], page.get("next_offset", 0)
        assert len(pages) < 1_000


@pytest.mark.parametrize("max_chars", [1_000, None, 35_000])
@pytest.mark.parametrize("enveloppe", [True, False])
def test_a_long_transcript_is_read_whole_across_pages(max_chars, enveloppe):
    paragraphes = _paragraphes(600)
    appel = {"uuid": "c-1", "duration": 4_500, "simple_transcript": paragraphes,
             "transcript": [{"word": "x", "start": 0.0, "end": 0.1}]}
    fake = _Fake({"data": appel} if enveloppe else appel)
    kw = {} if max_chars is None else {"max_chars": max_chars}
    pages = _tout_lire(fake, **kw)
    borne = max_chars or T.MAX_CHARS_DEFAULT

    lus = [p for page in pages for p in page["paragraphs"]]
    assert lus == paragraphes, "every paragraph once, in order, untouched"
    assert len(pages) > 1
    for page in pages:
        assert _poids(page) <= borne
        assert len(json.dumps(page)) < 40_000, "the whole result, envelope included"
        assert page["total_paragraphs"] == 600 and page["duration"] == 4_500
        assert "partial_paragraph" not in page and "next_offset" not in page
        assert "transcript" not in page, "never the word-level transcript"
    assert [c[0] for c in fake.calls] == ["get_call"] * len(pages)
    assert all(c[1] == ("c-1",) for c in fake.calls)


def test_the_cursor_comes_before_the_paragraphs():
    """A client that clips a long result still sees where to resume."""
    page = _call(_Fake({"simple_transcript": _paragraphes(400)}), call_uuid="c-1")
    cles = list(page)
    assert cles[-1] == "paragraphs"
    assert cles.index("next_start") < cles.index("paragraphs")
    assert page["next_start"] is not None
    assert f"start={page['next_start']}" in page["hint"]
    assert "next_start is null" in page["hint"]


def test_a_paragraph_larger_than_a_page_is_cut_and_resumed():
    enorme = "Un très long monologue, sans respiration. " * 400       # ~17k characters
    paragraphes = [{"speaker": 0, "start": 0.0, "text": "Bonjour."},
                   {"speaker": 1, "start": 2.0, "text": enorme},
                   {"speaker": 0, "start": 900.0, "text": "Merci, au revoir."}]
    pages = _tout_lire(_Fake({"data": {"simple_transcript": paragraphes}}), max_chars=4_000)

    assert pages[0]["paragraphs"] == [paragraphes[0]], "a whole paragraph is never cut to fill"
    coupees = [pg for pg in pages if "partial_paragraph" in pg]
    assert len(coupees) > 3
    for pg in coupees:
        assert pg["partial_paragraph"]["paragraph"] == 1
        assert pg["partial_paragraph"]["text_chars"] == len(enorme)
        assert pg["paragraphs"][0]["speaker"] == 1 and pg["paragraphs"][0]["start"] == 2.0
    morceaux = [pg["paragraphs"][0]["text"] for pg in coupees]
    assert "".join(morceaux) == enorme, "the pieces rebuild the paragraph, nothing lost"
    assert pages[-1]["paragraphs"][-1] == paragraphes[2]
    for pg in pages:
        assert _poids(pg) <= 4_000


@pytest.mark.parametrize("paragraphes", ["absent", None, [], ""])
def test_no_paragraph_transcript_says_so(paragraphes):
    appel = {"uuid": "c-2", "transcript": [{"word": "Bonjour.", "start": 0.1, "end": 0.6}]}
    if paragraphes != "absent":
        appel["simple_transcript"] = paragraphes
    page = _call(_Fake({"data": appel}), call_uuid="c-2")
    assert page["total_paragraphs"] == 0 and page["next_start"] is None
    assert page["paragraphs"] == []
    assert page["has_word_transcript"] is True
    assert "with_word_transcript" in page["hint"]


@pytest.mark.parametrize("kw,nom", [
    ({"start": -1}, "start"),
    ({"offset": -1}, "offset"),
    ({"max_chars": T.MAX_CHARS_MIN - 1}, "max_chars"),
    ({"max_chars": T.MAX_CHARS_MAX + 1}, "max_chars"),
    ({"fields": ["uuid"]}, "fields"),
])
def test_bad_arguments_are_refused_before_leexi_is_called(kw, nom):
    fake = _Fake({"simple_transcript": _paragraphes(3)})
    with pytest.raises(McpError, match=nom):
        _call(fake, call_uuid="c-1", **kw)
    assert fake.calls == []


def test_without_a_call_uuid_it_is_refused():
    fake = _Fake({"simple_transcript": _paragraphes(3)})
    with pytest.raises(McpError, match="call_uuid"):
        _call(fake)
    assert fake.calls == []


@pytest.mark.parametrize("kw,nom", [
    ({"start": 3}, "start"),                  # past the last paragraph: not an empty page
    ({"start": 1, "offset": 10_000}, "offset"),
])
def test_a_cursor_outside_the_transcript_is_refused(kw, nom):
    with pytest.raises(McpError, match=nom):
        _call(_Fake({"simple_transcript": _paragraphes(3)}), call_uuid="c-1", **kw)


def test_op_get_still_serves_the_transcript_whole():
    """The served contract of `op='get'` is not changed by the new op."""
    paragraphes = _paragraphes(400)
    out = _call(_Fake({"data": {"uuid": "c-1", "simple_transcript": paragraphes}}),
                call_uuid="c-1", **{"op": "get"})
    assert out["data"]["simple_transcript"] == paragraphes
