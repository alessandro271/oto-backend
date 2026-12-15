"""Leexi tools — recorded calls and meetings, transcripts, notes.

Wraps `oto.tools.leexi.client.LeexiClient` (API v1, Basic `KEY_ID:KEY_SECRET`).
Five tools, one per family of the upstream API: calls, notes, meetings,
users, teams.

Two scopes govern what the organization sees, and they must be told apart
to read an empty result without picking the wrong diagnosis:

- the **call access scope** is attached to the key on the Leexi side (the whole
  company / a user's access / access rules). Out of scope,
  a call is not listed, and when requested directly it answers 404. An empty list
  can therefore be a perfectly valid setting;
- the **permission scopes** (`read_calls`, `write_users`…) decide which
  endpoints are reachable. Without the scope, it is a 403, and the message says so.

⚠️ **A new key only carries `read_calls`**: user and
team writes — which commit the customer's BILLED LICENSES — require scopes
that a Leexi admin must grant explicitly. This connector does not get around that
notch, it NAMES it when upstream refuses. That is also why the connection probe
queries `/calls` and not `/users`: probing elsewhere would make a healthy but restricted
key pass for a dead one.

Client calls are written out in plain form (`_client().list_calls(…)`): that is what
makes them verifiable by the version-skew probe
(`test_tools_client_methods_exist`).
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, output_projection
from ..connectors import verify as connector_verify
from . import leexi_transcript


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


# A search page served whole calls — prompt outputs, chapters, tasks — about 30-40k
# characters per call, so a page of 100 was cut at the tool's 120k ceiling and filled a
# run's context before its first step ended (signal #1917, 21 Nov 2026), while the
# docstring promised "only the metadata". These are the columns of a Leexi call that
# carry bodies (read on a live page, 21 Nov 2026). FIXED list, so a key is present or
# absent on every page alike; the search view serves each as its size (`<key>_length`,
# `output_projection.summarize`). `simple_transcript` is not in it: it only comes when
# the caller asks for it (`with_transcript=True`), and then it is served whole.
_CORPS_D_APPEL = ("prompts", "chapters", "tasks", "mentioned_tasks", "scorecards",
                  "feedbacks")

_HINT_CALLS = ('Search view: heavy columns come as their size (`<key>_length`). '
               '`op="get"` (call_uuid) reads one call whole; `fields=["*"]` returns '
               'the page raw, `fields=[…]` picks the keys (`uuid` always kept).')


def _slim_calls(payload: Any, fields: Optional[list]) -> Any:
    """A search page, light by default (see `_CORPS_D_APPEL`)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return payload
    rows = [r for r in payload["data"] if isinstance(r, dict)]
    if len(rows) != len(payload["data"]):
        return payload
    vue, notice = output_projection.summarize(
        rows, body_fields=_CORPS_D_APPEL, fields=fields, always=("uuid",),
        hint=_HINT_CALLS)
    if notice is None and vue == rows:
        return payload
    return output_projection.with_notice({**payload, "data": vue}, notice, "projection")


# `op='get'` serves `simple_transcript` (paragraphs) AND `transcript` (every WORD with its
# timestamps): the word level is several times heavier than the paragraphs — a one-hour
# call came back as one line of 63k-130k chars that a client could not read back
# (signals #2435, #2445-#2447). Dropped by default, opt-in `with_word_transcript`.
_HINT_MOTS = ("Word-level `transcript` (per-word timestamps) omitted; the paragraph "
              "transcript is `simple_transcript`. `with_word_transcript=True` returns it.")


def _sans_transcript_mots(payload: Any) -> Any:
    """`op='get'` without the word-level `transcript` (flat call or `{"data": {...}}`).

    Dropped ONLY when a non-empty `simple_transcript` carries the text: a call whose
    paragraphs are missing or empty keeps its word-level transcript, the only text left."""
    if not isinstance(payload, dict):
        return payload
    appel = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if "transcript" not in appel or not appel.get("simple_transcript"):
        return payload
    allege = {k: v for k, v in appel.items() if k != "transcript"}
    out = {**payload, "data": allege} if appel is not payload else allege
    return output_projection.with_notice(
        out, {"omitted": ["transcript"], "hint": _HINT_MOTS}, "projection")


def _upstream_message(e) -> str:
    """Translates a Leexi refusal into an actionable message.

    This API's codes are unusually expressive (402 = subscription,
    409 = duplicate, 422 = incompatible state): returning them as-is would deprive
    the agent of the only information that distinguishes « retry » from « change
    something ».
    """
    status = e.status_code
    if status == 401:
        return ("Leexi rejected the key (401) — check the API Key ID and Key "
                "Secret configured on this connector (Leexi: Settings → "
                "Company Settings → API Keys).")
    if status == 402:
        return ("Leexi: inactive subscription (402) — the key is good, but the "
                "Leexi account is not in good standing. Nothing to fix on the oto side.")
    if status == 403:
        return ("Leexi denied access (403) — the key exists but it lacks "
                "the scope for this operation. A new key only carries "
                "`read_calls`: the other scopes, and above all "
                "`write_users`/`write_teams` (which commit billed "
                "licenses), are granted by a Leexi admin.")
    if status == 404:
        return ("Leexi: not found (404). ⚠️ On a call, it can also "
                "mean « outside this key's scope » — the call access "
                "scope is set on the Leexi side, not here.")
    if status == 405:
        return ("Leexi: action impossible for this event (405) — past "
                "meeting, or no usable URL.")
    if status == 409:
        return ("Leexi: conflict (409) — already exists. A user email "
                "or team name already taken, a meeting already declared, or "
                "an assistant already launched.")
    if status == 422:
        return (f"Leexi: the request is valid but the resource cannot "
                f"change that way (422) — for example deleting a team that "
                f"still carries users or calls: {e.body}")
    if status == 429:
        return ("Leexi: too many requests (429) — 50/minute, and only "
                "10/minute for call creation. Retry in a moment.")
    if status in (500, 502, 503, 504):
        return f"Leexi is temporarily unavailable (HTTP {status}) — retry later."
    return f"Leexi refused the request (HTTP {status}): {e.body}"


def _verify(fields: dict, config: dict | None = None) -> None:  # noqa: ARG001
    """« Test the connection » probe: a real read on `/calls`.

    ⚠️ Probing `/users` would be the natural reflex and it would be WRONG: a new
    key only carries `read_calls`, so a perfectly valid key would answer
    403 there, and the button would show red on a healthy configuration.
    `/calls` is the only endpoint a default key can honor.

    An empty list is NOT a failure: it is a key whose access scope does not
    cover any call, which is a valid setting on the Leexi side.
    """
    from oto.tools.leexi.client import LeexiClient
    client = LeexiClient(key_id=fields["key_id"], key_secret=fields["key_secret"])
    client.probe()


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.leexi.client import LeexiClient

    connector_verify.register("leexi", _verify)

    def _client() -> LeexiClient:
        creds = access.resolve_credential_fields("leexi")
        return LeexiClient(key_id=creds["key_id"],
                           key_secret=creds["key_secret"])

    def _run(fn):
        """Translates a Leexi refusal into an actionable tool error."""
        try:
            return fn()
        except ValueError as e:
            raise _bad(str(e))
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))

    def _need(value, nom: str, op: str):
        if not value:
            raise _bad(f"op='{op}': `{nom}` required.")
        return value

    # --- calls ---------------------------------------------------------------

    @mcp.tool()
    def leexi_calls(
        op: Literal["search", "get", "transcript", "create", "presign"] = "search",
        call_uuid: Optional[str] = None,
        owner_uuid: Optional[list[str]] = None,
        participating_user_uuid: Optional[list[str]] = None,
        customer_email_address: Optional[list[str]] = None,
        customer_phone_number: Optional[list[str]] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        date_filter: Optional[str] = None,
        order: Optional[str] = None,
        with_transcript: bool = False,
        with_word_transcript: bool = False,
        fields: Optional[dict | list[str]] = None,
        extension: Optional[str] = None,
        page: Optional[int] = None,
        items: int = 10,
        start: int = 0,
        offset: int = 0,
        max_chars: int = leexi_transcript.MAX_CHARS_DEFAULT,
    ) -> Any:
        """Leexi — recorded calls and meetings, and their transcripts.

        This is where you find what was SAID: `op='get'` returns the call with
        its topics and paragraph transcript (`simple_transcript`; the word-level
        `transcript` only with `with_word_transcript=True`, or when the
        paragraphs are missing), whereas
        `op='search'` returns a light view: the heavy columns (`prompts`,
        `chapters`, `tasks`, `mentioned_tasks`, `scorecards`, `feedbacks`) come
        back as their size (`<key>_length`), named in `projection.omitted`.
        `fields=["*"]` = the raw page; `fields=[…]` = only those keys.

        `op`:
        - `search` — lists the calls within the key's scope. Filters by
          owner, participant, customer email or phone, and date window.
          ⚠️ An empty list may simply mean the key has no access
          to any call: the scope is set on the Leexi side.
        - `get` — one call WITH its transcript (`call_uuid`), in one result:
          too big past ~30 min of call, use `transcript`.
        - `transcript` — a call's paragraph transcript in pages of whole
          paragraphs (`start` = paragraph index). Read pages until
          `next_start` is null; never treat an unread page as having no content.
        - `create` — registers an imported call (`fields`). Requires that the
          file has already been uploaded via `op='presign'`; creation is
          asynchronous and the summary only arrives several minutes later.
        - `presign` — requests the upload URL for a recording
          (`extension`), first step of an import.

        ⚠️ A 404 on `op='get'` does not mean « does not exist »: a call
        outside the key's scope answers 404, on purpose.

        Args:
            op: search | get | transcript | create | presign.
            call_uuid: op='get'/'transcript' — the call to read.
            owner_uuid: op='search' — filter by owner(s).
            participating_user_uuid: op='search' — filter by participant(s).
            customer_email_address: op='search' — filter by customer email(s).
            customer_phone_number: op='search' — filter by customer phone(s).
            date_from: op='search' — start of the window (ISO 8601).
            date_to: op='search' — end of the window (ISO 8601).
            date_filter: op='search' — bounded field: created_at | performed_at | updated_at.
            order: op='search' — sort, e.g. 'performed_at desc'.
            with_transcript: op='search' — attaches the paragraph transcript
                (`simple_transcript`, served whole: heavy response).
            with_word_transcript: op='get' — also return the word-level
                `transcript` (per-word timestamps; several times heavier, same
                text as `simple_transcript`). Off by default; kept anyway
                when `simple_transcript` is missing or empty.
            fields: op='search' — a LIST of keys kept on each call (`uuid`
                always kept), `["*"]` for every column. op='create' — the call
                body, an OBJECT (direction, external_id, performed_at,
                recording_s3_key, user_uuid required).
            extension: op='presign' — file extension, e.g. 'mp3'.
            page: page number.
            items: rows per page (1-100, default 10).
            start: op='transcript' — first paragraph of the page (0 = the
                beginning); then pass each page's `next_start`, until it is null.
            offset: op='transcript' — only to resume a cut paragraph: the
                page's `next_offset`, passed with `start=next_start`.
            max_chars: op='transcript' — page size in characters (1000-35000,
                default 25000).
        """
        if op == "search" and fields is not None and not (
                isinstance(fields, list) and fields):
            raise _bad("op='search': `fields` is a non-empty list of keys to keep, "
                       'or `["*"]` for every column (omit it for the light view).')
        if op == "create" and fields is not None and not isinstance(fields, dict):
            raise _bad("op='create': `fields` is the call body, an object.")
        if op in ("get", "transcript", "presign") and fields is not None:
            raise _bad(f"op='{op}' does not use `fields`.")
        if op == "search":
            return _slim_calls(_run(lambda: _client().list_calls(
                page=page, items=items, order=order, date_filter=date_filter,
                date_from=date_from, date_to=date_to,
                owner_uuid=owner_uuid,
                participating_user_uuid=participating_user_uuid,
                customer_email_address=customer_email_address,
                customer_phone_number=customer_phone_number,
                with_simple_transcript=with_transcript or None)), fields)
        if op == "get":
            _need(call_uuid, "call_uuid", op)
            appel = _run(lambda: _client().get_call(call_uuid))
            return appel if with_word_transcript else _sans_transcript_mots(appel)
        if op == "transcript":
            _need(call_uuid, "call_uuid", op)
            _run(lambda: leexi_transcript.check_args(start, offset, max_chars))
            appel = _run(lambda: _client().get_call(call_uuid))
            return _run(lambda: leexi_transcript.page(
                appel, call_uuid=call_uuid, start=start, offset=offset,
                max_chars=max_chars))
        if op == "create":
            _need(fields, "fields", op)
            return _run(lambda: _client().create_call(fields))
        if op == "presign":
            _need(extension, "extension", op)
            return _run(lambda: _client().presign_recording_url(extension))
        raise _bad(f"`op` invalid: {op!r} "
                   "(expected: search | get | transcript | create | presign).")

    # --- notes ---------------------------------------------------------------

    @mcp.tool()
    def leexi_notes(
        op: Literal["list", "get", "update", "delete"] = "list",
        call_uuid: Optional[str] = None,
        note_uuid: Optional[str] = None,
        prompt_uuid: Optional[str] = None,
        locale: Optional[str] = None,
        text: Optional[str] = None,
        page: Optional[int] = None,
        items: int = 10,
    ) -> Any:
        """Leexi — the notes produced on a call (summaries, meeting minutes).

        These are the outputs of Leexi prompts: this is where the minutes of a
        meeting live, rather than in the raw transcript.

        `op`:
        - `list` — notes of a call (`call_uuid` required: the API exposes no
          global list). ⚠️ Only notes of category `summary` or `text`
          exist for this API — the absence of the others is not a defect.
        - `get` — one note (`note_uuid`).
        - `update` — REPLACES the text of a language (`locale` + `text`); it is
          not a merge, the previous content of that language is lost.
        - `delete` — deletes a note, no trash.

        Args:
            op: list | get | update | delete.
            call_uuid: op='list' — the call whose notes are read (required).
            note_uuid: op='get'/'update'/'delete' — the targeted note.
            prompt_uuid: op='list' — keep only the notes of this prompt.
            locale: op='update' — language of the rewritten note.
            text: op='update' — the new text (replaces).
            page: page number.
            items: rows per page (1-100, default 10).
        """
        if op == "list":
            _need(call_uuid, "call_uuid", op)
            return _run(lambda: _client().list_call_notes(
                call_uuid, page=page, items=items, prompt_uuid=prompt_uuid))
        if op == "get":
            _need(note_uuid, "note_uuid", op)
            return _run(lambda: _client().get_call_note(note_uuid))
        if op == "update":
            _need(note_uuid, "note_uuid", op)
            _need(locale, "locale", op)
            _need(text, "text", op)
            return _run(lambda: _client().update_call_note(note_uuid, locale, text))
        if op == "delete":
            _need(note_uuid, "note_uuid", op)
            return _run(lambda: _client().delete_call_note(note_uuid))
        raise _bad(f"`op` invalid: {op!r} (expected: list | get | update | delete).")

    # --- meetings ------------------------------------------------------------

    @mcp.tool()
    def leexi_meetings(
        op: Literal["list", "get", "create", "delete", "launch_bot"] = "list",
        meeting_uuid: Optional[str] = None,
        origin: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        date_filter: Optional[str] = None,
        order: Optional[str] = None,
        fields: Optional[dict] = None,
        stop_task: Optional[bool] = None,
        page: Optional[int] = None,
        items: int = 10,
    ) -> Any:
        """Leexi — known meetings, and the assistant sent to them.

        A meeting (« meeting event ») is an appointment that Leexi knows about,
        coming from the calendar, a manual entry or the API — distinct from a
        call, which is an already-processed recording. The assistant is launched on the
        former and produces the latter.

        `op`:
        - `list` — known meetings, filterable by origin and date window.
        - `get` — one meeting (`meeting_uuid`).
        - `create` — declares a meeting (`fields`). `to_record=True` requests
          recording.
        - `delete` — removes a meeting.
        - `launch_bot` — ⚠️ **sends the assistant INTO the meeting**, where the
          participants will see it join. `stop_task=True` does the opposite and
          removes an assistant already running: it is the same upstream endpoint
          for both directions.

        Args:
            op: list | get | create | delete | launch_bot.
            meeting_uuid: the targeted meeting (get, delete, launch_bot).
            origin: op='list' — calendar | manual | api.
            date_from: op='list' — start of the window (ISO 8601).
            date_to: op='list' — end of the window (ISO 8601).
            date_filter: op='list' — bounded field: start_time | end_time.
            order: op='list' — sort, e.g. 'start_time desc'.
            fields: op='create' — body (end_time, internal, meeting_url,
                organizer, owned, start_time, to_record, user_uuid required).
            stop_task: op='launch_bot' — True removes the assistant instead of sending it.
            page: page number.
            items: rows per page (1-100, default 10).
        """
        if op == "list":
            return _run(lambda: _client().list_meeting_events(
                page=page, items=items, order=order, origin=origin,
                date_filter=date_filter, date_from=date_from, date_to=date_to))
        if op == "get":
            _need(meeting_uuid, "meeting_uuid", op)
            return _run(lambda: _client().get_meeting_event(meeting_uuid))
        if op == "create":
            _need(fields, "fields", op)
            return _run(lambda: _client().create_meeting_event(fields))
        if op == "delete":
            _need(meeting_uuid, "meeting_uuid", op)
            return _run(lambda: _client().delete_meeting_event(meeting_uuid))
        if op == "launch_bot":
            _need(meeting_uuid, "meeting_uuid", op)
            return _run(lambda: _client().launch_meeting_assistant(
                meeting_uuid, stop_task=stop_task))
        raise _bad(f"`op` invalid: {op!r} "
                   "(expected: list | get | create | delete | launch_bot).")

    # --- users ---------------------------------------------------------------

    @mcp.tool()
    def leexi_users(
        op: Literal["list", "get", "create", "update", "deactivate"] = "list",
        user_uuid: Optional[str] = None,
        fields: Optional[dict] = None,
        page: Optional[int] = None,
        items: int = 10,
    ) -> Any:
        """Leexi — the workspace users, and their licenses.

        Mostly used to resolve a `user_uuid` (the one required to create a
        call) and to see who consumes a license.

        ⚠️ **The writes here commit the customer's billing**: creating a
        user consumes a license, and so does reactivating one. They require the
        `write_users` scope, which a new key does NOT have — a Leexi admin must
        grant it, and that is the real safeguard. A 403 refusal says exactly that.

        ⚠️ `deactivate` deletes nothing: calls and history stay,
        sessions drop, the license is freed. The upstream HTTP verb says
        « delete », the effect is a deactivation. Reactivate = `update` with
        `{"active": true}`.

        `op`: `list` | `get` | `create` (fields) | `update` (fields) | `deactivate`.

        Args:
            op: list | get | create | update | deactivate.
            user_uuid: the targeted user (get, update, deactivate).
            fields: op='create' — email, name, team_uuid required; roles,
                license, send_welcome_email optional. op='update' — fields to
                change, including active.
            page: page number.
            items: rows per page (1-100, default 10).
        """
        if op == "list":
            return _run(lambda: _client().list_users(page=page, items=items))
        if op == "get":
            _need(user_uuid, "user_uuid", op)
            return _run(lambda: _client().get_user(user_uuid))
        if op == "create":
            _need(fields, "fields", op)
            return _run(lambda: _client().create_user(fields))
        if op == "update":
            _need(user_uuid, "user_uuid", op)
            _need(fields, "fields", op)
            return _run(lambda: _client().update_user(user_uuid, fields))
        if op == "deactivate":
            _need(user_uuid, "user_uuid", op)
            return _run(lambda: _client().deactivate_user(user_uuid))
        raise _bad(f"`op` invalid: {op!r} "
                   "(expected: list | get | create | update | deactivate).")

    # --- teams ---------------------------------------------------------------

    @mcp.tool()
    def leexi_teams(
        op: Literal["list", "get", "create", "update", "delete"] = "list",
        team_uuid: Optional[str] = None,
        fields: Optional[dict] = None,
        page: Optional[int] = None,
        items: int = 10,
    ) -> Any:
        """Leexi — the workspace teams.

        A team carries users and their calls; its `uuid` is required
        to create a user.

        ⚠️ Writes under the `write_teams` scope, which a new key does not have.
        ⚠️ `delete` ONLY works on a team with no users or calls (otherwise
        422): for all the others, deactivate it with
        `op='update' fields={"active": false}`, which the vendor recommends.

        `op`: `list` | `get` | `create` (fields) | `update` (fields) | `delete`.

        Args:
            op: list | get | create | update | delete.
            team_uuid: the targeted team (get, update, delete).
            fields: op='create' — name required, active optional.
                op='update' — name and/or active.
            page: page number.
            items: rows per page (1-100, default 10).
        """
        if op == "list":
            return _run(lambda: _client().list_teams(page=page, items=items))
        if op == "get":
            _need(team_uuid, "team_uuid", op)
            return _run(lambda: _client().get_team(team_uuid))
        if op == "create":
            _need(fields, "fields", op)
            return _run(lambda: _client().create_team(fields))
        if op == "update":
            _need(team_uuid, "team_uuid", op)
            _need(fields, "fields", op)
            return _run(lambda: _client().update_team(team_uuid, fields))
        if op == "delete":
            _need(team_uuid, "team_uuid", op)
            return _run(lambda: _client().delete_team(team_uuid))
        raise _bad(f"`op` invalid: {op!r} "
                   "(expected: list | get | create | update | delete).")
