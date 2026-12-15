"""Changing the student's Anki: notes, text, images and media (#1203 Wave 4).

Plan ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design, 6 and 7*. On every
transport (owner's Q9), with Wave 3's order (``propose_anki``): the change
switch, the activity bar's Stop, the capability probe, read first, then
``anki_access.propose_remote``.

* ``anki_add_notes`` -- new notes, made at once; more than 50 ask first.
* ``anki_update_note`` -- one note's fields and/or its tags.
* ``anki_delete_notes`` -- always asks first; cannot be undone from WIMI.
* ``anki_add_image_to_note`` -- one image into one field, from one of the
  four sources of #1153: bytes or SVG sent in the call (``data_base64`` /
  ``svg``), a file on this computer (``path``, asked about unless its folder
  is trusted; refused over stdio when it is not), an image WIMI already has
  (``media_id``), or an image on the question bank page (``bank_ref`` /
  ``bank_selector``, only where there is a pane). Every one goes through
  ``app.image_intake.intake`` first, unchanged.
* ``anki_delete_media_file`` -- always asks first (owner's Q16).

**Card text** (owner's Q17, R2-Q1, R2-Q2). Every field is cleaned by
``app.anki.field_html.sanitise_field`` before anything reads or describes
it, and the reply says what cleaning took out. Then whose words it is:

1. In a run over a session that records **metadata only**, card text is
   refused by the run's own rule, before anything else. An image is NOT
   (owner, #1203 comment 16444: "No, allow images"), unlike an image on a
   WIMI entry (#1153 comment 15753, unchanged).
2. In a run that **copies text**, there is no words check; the notes are
   tagged ``WIMI::copied-from-bank`` too (``words: copied``).
3. With the student's messages (the panel), each field's words, as
   :func:`app.anki.field_html.card_text` reduces them, must be in one of
   them, ``ask_user`` answers included (PR #1201); a field may be any part
   of a message, so one sentence may be split into a front and a back.
   ``words: checked``.
4. With no messages to check against (an outside client, stdio), the text
   is filed ``words: unverified`` and the change **asks first**: the
   student's Accept is the check.

Tags, deck, note type and field names are not card text.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Sequence

from mcp.server.fastmcp import Context, FastMCP

from mcp_tools._paging import dump
from mcp_tools.anki_access import (
    ANKI_ACTION_MISSING_CODE, missing_message, probe, propose_remote,
    served_switch_refusal, stopped_refusal, unread_refusal,
)
from mcp_tools.context import (
    ProfileUnavailable, ServerContext, open_served_profile, student_messages_of,
)
from mcp_tools.proposals import _error, _who, batches_for, proposing_tool, session_of

__all__ = ["NOTE_TOOLS", "TOOL_ACTIONS", "WORDS_REFUSAL", "check_card_words", "register"]

#: Each tool and the AnkiConnect actions it calls, for the probe.
TOOL_ACTIONS: Dict[str, Sequence[str]] = {
    "anki_add_notes": ("modelNames", "modelFieldNames", "deckNames", "multi", "addNote",
                       "getMediaFilesNames"),
    "anki_update_note": ("notesInfo", "updateNote", "addTags", "getMediaFilesNames"),
    "anki_delete_notes": ("notesInfo", "deleteNotes"),
    "anki_add_image_to_note": ("notesInfo", "getMediaFilesNames", "retrieveMediaFile",
                               "storeMediaFile", "updateNoteFields", "addTags",
                               "findNotes", "deleteMediaFile"),
    "anki_delete_media_file": ("getMediaFilesNames", "findNotes", "deleteMediaFile"),
}

NOTE_TOOLS = tuple(TOOL_ACTIONS)

#: Decision 14's sentence, with "card text" for "reflection" (Design, 6).
WORDS_REFUSAL = (
    "Nothing was changed in Anki. The card text in the field {name} has to be "
    "the student's own words, copied exactly from what they wrote to you in "
    "this conversation, and these words are not in any of their messages. "
    "Ask the student what the card should say (you may offer wordings with "
    "ask_user and write the one they pick), then use their words.")

#: The image sources, as the tool's arguments name them.
_SOURCES = ("data_base64", "svg", "path", "media_id", "bank_ref", "bank_selector")


class _Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _access(ctx: ServerContext, mcp):
    from mcp_tools.anki import _access as access_of
    return access_of(ctx, mcp)


def check_card_words(ctx: ServerContext, fields: Dict[str, str]):
    """``(words, refusal)`` for cleaned ``fields`` (module docstring, 2 to
    4): ``"copied"``, ``"unverified"``, ``"checked"``, or a refusal."""
    from app.anki.field_html import card_text
    from database.proposal_ops_content import (
        WORDS_CHECKED, WORDS_COPIED, WORDS_UNVERIFIED, normalise_words,
    )
    scope = getattr(ctx, "loop_run", None)
    if scope is not None and scope.collect_mode == "with_text":
        return WORDS_COPIED, None
    messages = student_messages_of(ctx)
    if messages is None:
        return WORDS_UNVERIFIED, None
    said = [normalise_words(m) for m in messages]
    for name, value in fields.items():
        wanted = normalise_words(card_text(value))
        if wanted and not any(wanted in m for m in said):
            return None, WORDS_REFUSAL.format(name=name)
    return WORDS_CHECKED, None


def _run_refusal(ctx: ServerContext, *, text: bool = False):
    """A run over a session that records metadata only refuses card text
    before anything else is asked or read (Design, 6). Images into Anki are
    allowed there (owner, #1203 comment 16444)."""
    scope = getattr(ctx, "loop_run", None)
    if scope is None or getattr(scope, "collect_mode", "metadata") == "with_text":
        return None
    from mcp_tools.proposals import METADATA_ONLY_ANKI_MESSAGE, METADATA_ONLY_CODE
    if text:
        return _error(METADATA_ONLY_CODE, METADATA_ONLY_ANKI_MESSAGE)
    return None


def _gate(ctx: ServerContext, mcp, context, tool: str):
    """The change switch, the bar's Stop and the probe: ``(session, access,
    None)`` or ``(.., .., error reply)``."""
    from app.anki.errors import AnkiError
    from database.exceptions import ProfileSchemaMismatchError
    from mcp_tools.propose_anki import _anki_failure
    session = session_of(context)
    try:
        refusal = served_switch_refusal(ctx, change=True)
    except ProfileUnavailable as exc:
        return session, None, _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return session, None, _error(f"profile_schema_{exc.state}", str(exc))
    if refusal is not None:
        return session, None, _error(*refusal)
    access = _access(ctx, mcp)
    stopped = stopped_refusal(access)
    if stopped is not None:
        return session, access, _error(*stopped)
    try:
        found = probe(ctx, session)
    except AnkiError as exc:
        return session, access, _anki_failure(ctx, session, exc)
    except ProfileUnavailable as exc:
        return session, access, _error(exc.code, str(exc))
    missing = found.missing(TOOL_ACTIONS[tool])
    if missing:
        return session, access, _error(ANKI_ACTION_MISSING_CODE, missing_message(missing))
    return session, access, None


def _clean(fields: Any, where: str = ""):
    """``(fields, media, removed)`` cleaned, or raise ``_Refused``."""
    from app.anki.field_html import FieldError, sanitise_fields
    try:
        return sanitise_fields(fields)
    except FieldError as exc:
        raise _Refused(f"field_{exc.code}", f"Nothing was changed in Anki. {where}{exc.message}")


def _summary(prepared: Dict[str, Any]) -> Dict[str, Any]:
    """A short reply in place of the card, which may hold a whole note's
    text (the 40 KB reply cap)."""
    preview = prepared.get("preview") or {}
    return {"sentence": preview.get("sentence")}


def _note_ids_seen(ctx: ServerContext, session, reply_text: str) -> None:
    """Notes this conversation added count as read by it: it wrote them."""
    try:
        reply = json.loads(reply_text)
    except (TypeError, ValueError):
        return
    result = reply.get("result") if isinstance(reply, dict) else None
    if not isinstance(result, dict):
        return
    from mcp_tools.anki_access import _seen
    seen = _seen(ctx, session)
    for n in result.get("notes") or []:
        if isinstance(n, int) and not isinstance(n, bool):
            seen["notes"].add(n)


def _with(reply_text: str, **extra) -> str:
    try:
        reply = json.loads(reply_text)
    except (TypeError, ValueError):
        return reply_text
    if not isinstance(reply, dict) or reply.get("error"):
        return reply_text
    reply.update({k: v for k, v in extra.items() if v})
    return dump(reply)


def _guarded(build):
    from mcp_tools.propose_anki import _Refused as _ArgumentRefused
    try:
        return build()
    except (_Refused, _ArgumentRefused) as exc:
        return _error(exc.code, exc.message)


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the note, image and media tools to ``mcp``, on every transport."""
    from mcp_tools.propose_anki import _ids, _which

    def file(tool, op_name, payload, *, session, access, rationale, summarise=True):
        kwargs: Dict[str, Any] = {"rationale": rationale, "session": session,
                                  "batches": batches_for(ctx)}
        if summarise:
            kwargs["summarise"] = _summary
        return propose_remote(ctx, op_name, payload, access=access, tool=tool, **kwargs)

    @proposing_tool(mcp, name="anki_add_notes", description=(
        "Add notes to the student's Anki. notes is a list of {deck, model, "
        "fields, tags?}: the deck must exist (anki_create_deck makes one), "
        "model is a note type (anki_list_note_types; anki_get_note_type gives "
        "its field names), fields maps each field name to its text (HTML; "
        "cloze {{c1::...}} and MathJax \\(...\\) pass as text). Card text must "
        "be the student's own words from this conversation (a field may be any "
        "part of one of their messages; offer wordings with ask_user and use "
        "the one they pick). WIMI removes scripts, event handlers and unsafe "
        "links and refuses an image from outside Anki's media folder; add "
        "images with anki_add_image_to_note. Made at once, marked and tagged "
        "WIMI::assistant; the student can undo it while no card of it has been "
        "reviewed. More than 50 notes asks the student first."))
    def anki_add_notes(context: Context, notes: List[Dict[str, Any]],
                       rationale: Optional[str] = None) -> str:
        def build():
            if not isinstance(notes, list) or not notes:
                raise _Refused("bad_argument", "Give at least one note to add.")
            if _run_refusal(ctx, text=True):
                return _run_refusal(ctx, text=True)
            session, access, refused = _gate(ctx, mcp, context, "anki_add_notes")
            if refused:
                return refused
            cleaned, media, removed, all_fields = [], [], {}, {}
            for i, note in enumerate(notes, start=1):
                if not isinstance(note, dict):
                    raise _Refused("bad_argument", f"Note {i} is not an object.")
                fields, names, took = _clean(note.get("fields"), f"Note {i}: ")
                cleaned.append({"deck": note.get("deck"), "model": note.get("model"),
                                "fields": fields, "tags": note.get("tags") or []})
                media.extend(n for n in names if n not in media)
                for k, v in took.items():
                    removed[k] = removed.get(k, 0) + v
                for name, value in fields.items():
                    all_fields[f"{name} of note {i}" if len(notes) > 1 else name] = value
            words, refusal = check_card_words(ctx, all_fields)
            if refusal:
                return _error("not_their_words", refusal)
            reply = file("anki_add_notes", "anki.add_notes",
                         {"notes": cleaned, "words": words, "media": media},
                         session=session, access=access, rationale=rationale)
            _note_ids_seen(ctx, session, reply)
            return _with(reply, removed=removed, words=words)
        return _guarded(build)

    @proposing_tool(mcp, name="anki_update_note", description=(
        "Change one note in the student's Anki: fields (an object of field "
        "name to its new text; only the fields given change) and/or tags (the "
        "student's own tags, all of them: this list replaces them; WIMI's own "
        "tags stay). Read the note first in this conversation. Card text must "
        "be the student's own words from this conversation, as for "
        "anki_add_notes, and is cleaned the same way. Made at once, marked and "
        "tagged WIMI::assistant; the student can undo it while the note still "
        "reads as you left it."))
    def anki_update_note(context: Context, note_id: int,
                         fields: Optional[Dict[str, str]] = None,
                         tags: Optional[List[str]] = None,
                         rationale: Optional[str] = None) -> str:
        def build():
            nid = _ids(note_id, "note")[0]
            if not fields and tags is None:
                raise _Refused("bad_argument", "Give fields, tags or both.")
            if fields and _run_refusal(ctx, text=True):
                return _run_refusal(ctx, text=True)
            session, access, refused = _gate(ctx, mcp, context, "anki_update_note")
            if refused:
                return refused
            unread = unread_refusal(ctx, session, notes=[nid])
            if unread is not None:
                return _error(*unread)
            payload: Dict[str, Any] = {"note_id": nid}
            removed: Dict[str, int] = {}
            words = None
            if fields:
                clean, media, removed = _clean(fields)
                words, refusal = check_card_words(ctx, clean)
                if refusal:
                    return _error("not_their_words", refusal)
                payload.update(fields=clean, media=media, words=words)
            if tags is not None:
                payload["tags"] = tags
            reply = file("anki_update_note", "anki.update_note", payload,
                         session=session, access=access, rationale=rationale)
            return _with(reply, removed=removed, words=words)
        return _guarded(build)

    @proposing_tool(mcp, name="anki_delete_notes", description=(
        "Delete notes in the student's Anki, with EVERY card of them and their "
        "review history. Name them by note_ids, or by an Anki search in query "
        "(run that search with anki_find_notes first). Read them first in this "
        "conversation. Always asks the student first and waits for their "
        "answer, and cannot be undone from WIMI. To keep them out of reviews "
        "instead, suspend their cards."))
    def anki_delete_notes(context: Context, note_ids: Optional[List[int]] = None,
                          query: Optional[str] = None,
                          rationale: Optional[str] = None) -> str:
        def build():
            ids, search = _which(note_ids, query, "note")
            payload: Dict[str, Any] = {}
            if ids is not None:
                payload["note_ids"] = ids
            return _change_notes(context, ids, search, payload, rationale)
        return _guarded(build)

    def _change_notes(context, ids, search, payload, rationale):
        """Wave 3's steps for a change named by ids or a search
        (``propose_anki._change``), with this module's probe list."""
        from app.anki.errors import AnkiError
        from mcp_tools.anki_access import run_anki
        from mcp_tools.propose_anki import _anki_failure
        session, access, refused = _gate(ctx, mcp, context, "anki_delete_notes")
        if refused:
            return refused
        if search:
            found = probe(ctx, session)
            if found.missing(["findNotes"]):
                return _error(ANKI_ACTION_MISSING_CODE, missing_message(["findNotes"]))
        unread = unread_refusal(ctx, session, notes=ids or (), note_search=search)
        if unread is not None:
            return _error(*unread)
        if search:
            try:
                payload["note_ids"] = run_anki(ctx, lambda c: c.find_notes(search))
            except AnkiError as exc:
                return _anki_failure(ctx, session, exc)
            except ProfileUnavailable as exc:
                return _error(exc.code, str(exc))
            if not payload["note_ids"]:
                return _error("nothing_found",
                              "Nothing was changed: that search finds no notes.")
        return file("anki_delete_notes", "anki.delete_notes", payload, session=session,
                    access=access, rationale=rationale, summarise=False)

    @proposing_tool(mcp, name="anki_add_image_to_note", description=(
        "Add one image to a field of a note in the student's Anki (it goes "
        "after the field's text). Read the note first in this conversation. "
        "Give exactly one source: data_base64 (a PNG, JPEG, GIF, WebP or BMP "
        "as base64, 5 MB at most), svg (an SVG drawing as text, 1 MB at most), "
        "path (a full path to an image file on this computer; WIMI asks the "
        "student first unless its folder is trusted), media_id (an image WIMI "
        "already has: list_images), or bank_ref / bank_selector (an image on "
        "the question bank page, from bank_list_images; not over "
        "--mcp-server). WIMI checks the image from its bytes, stores it in "
        "Anki's media folder as wimi-<checksum>.<ext> and adds it with alt as "
        "its caption. Made at once, marked and tagged WIMI::assistant; the "
        "student can undo it."))
    def anki_add_image_to_note(context: Context, note_id: int, field: str,
                               data_base64: Optional[str] = None,
                               svg: Optional[str] = None,
                               path: Optional[str] = None,
                               media_id: Optional[int] = None,
                               bank_ref: Optional[str] = None,
                               bank_selector: Optional[str] = None,
                               alt: Optional[str] = None,
                               filename: Optional[str] = None,
                               rationale: Optional[str] = None) -> str:
        given = {"data_base64": data_base64, "svg": svg, "path": path,
                 "media_id": media_id, "bank_ref": bank_ref, "bank_selector": bank_selector}

        def build():
            nid = _ids(note_id, "note")[0]
            chosen = [k for k, v in given.items() if v not in (None, "")]
            if len(chosen) != 1:
                raise _Refused("bad_argument", "Give exactly one image source: " +
                               ", ".join(_SOURCES) + ".")
            source = chosen[0]
            session, access, refused = _gate(ctx, mcp, context, "anki_add_image_to_note")
            if refused:
                return refused
            unread = unread_refusal(ctx, session, notes=[nid])
            if unread is not None:
                return _error(*unread)
            return _add_image(context, session, access, nid, str(field or "").strip(),
                              source, given[source], alt, filename, rationale)
        return _guarded(build)

    def _add_image(context, session, access, nid, field_name, source, value, alt,
                   filename, rationale):
        from app.anki.field_html import media_name_for
        from app.image_intake import IntakeError
        from mcp_tools.images import (
            STDIO_CAP_MESSAGE, STDIO_PENDING_CAP, _hop, _pending_adds,
        )
        if not field_name:
            return _error("bad_argument", "Name the field the image goes into.")
        folders: List[str] = []
        flags: Dict[str, Any] = {}
        try:
            with open_served_profile(ctx) as (_served, db):
                if ctx.apply is None and source != "media_id":
                    waiting = _pending_adds(db)
                    if waiting >= STDIO_PENDING_CAP:
                        return _error("too_many_waiting", STDIO_CAP_MESSAGE.format(
                            count=waiting, cap=STDIO_PENDING_CAP))
                if source == "path":
                    folders.extend(db.get_trusted_image_folders())
                if source in ("bank_ref", "bank_selector"):
                    flags["control"] = db.is_browser_control_enabled()
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        try:
            got = _image_source(context, session, access, source, value, folders, flags,
                                filename)
        except IntakeError as exc:
            return _error(f"image_{exc.code}", exc.message)
        if isinstance(got, str):
            return got  # a refusal
        checked, src, extra = got
        caption = extra.pop("_caption", None)
        if alt in (None, "") and caption:
            alt = caption  # Design, 6: the caption WIMI has
        payload: Dict[str, Any] = {
            "note_id": nid, "field": field_name,
            "filename": media_name_for(checked.sha256, checked.ext),
            "sha256": checked.sha256, "mime_type": checked.mime_type,
            "bytes": len(checked.data), "source": src,
        }
        if alt not in (None, ""):
            payload["alt"] = alt
        file_uuid = None
        if source == "media_id":
            payload["media_id"] = int(value)
        else:
            saved = _hop(ctx, "save", {"data": checked.data, "name": checked.name,
                                       "mime_type": checked.mime_type})
            if not saved.get("ok"):
                return _error(saved.get("code") or "media_failed",
                              saved.get("message") or "WIMI could not keep the image.")
            file_uuid = payload["file_uuid"] = saved["file_uuid"]
        text = file("anki_add_image_to_note", "anki.add_image_to_note", payload,
                    session=session, access=access, rationale=rationale, summarise=False)
        try:
            reply = json.loads(text)
        except (TypeError, ValueError):
            reply = {}
        if file_uuid is not None:
            if reply.get("proposal_id") is None:
                _hop(ctx, "discard", {"file_uuid": file_uuid})
            elif reply.get("status") not in ("applied", "pending"):
                _hop(ctx, "release", {"proposal_ids": [reply["proposal_id"]]})
        if reply.get("error"):
            return text
        reply["image"] = {"mime_type": checked.mime_type, "width": checked.width,
                          "height": checked.height, "bytes": len(checked.data),
                          "removed": dict(checked.removed)}
        reply.update(extra)
        return dump(reply)

    def _image_source(context, session, access, source, value, folders, flags, filename):
        """``(checked, source dict, reply extras)`` or a refusal reply."""
        from app.image_intake import decode_client_base64, intake
        if source in ("data_base64", "svg"):
            if source == "data_base64":
                data = decode_client_base64(value)
            else:
                if not isinstance(value, str):
                    return _error("bad_argument", "svg must be the SVG's text.")
                data = value.encode("utf-8")
            checked = intake(data, source_kind="client", declared_name=filename or (
                "drawing.svg" if source == "svg" else ""))
            client = ("The assistant panel" if ctx.origin_kind == "panel"
                      else _who(session).get("client"))
            return checked, {"kind": "client", **({"client": client} if client else {})}, {}
        if source == "media_id":
            return _wimi_image(int(value))
        if source == "path":
            return _disk_image(session, value, folders)
        return _bank_image(access, source, value, flags)

    def _wimi_image(media_id):
        from app.image_intake import RASTER_MAX_BYTES
        try:
            with open_served_profile(ctx) as (served, db):
                media = db.get_media_by_id(media_id)
                if media is None:
                    return _error("not_found", f"WIMI has no image {media_id}. "
                                               "list_images lists them.")
                from app.media_manager import MediaManager
                from mcp_tools.images import _StdlibLogger
                manager = MediaManager(base_path=ctx.app_data_dir, user_id=served.user_id,
                                       username=served.username,
                                       error_logger=_StdlibLogger())
                path = manager.get_media_path(0, media.file_uuid)
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        if path is None or not path.is_file():
            return _error("not_found", f"Image {media_id}'s file is not on this computer.")
        from app.image_intake import intake
        try:
            with open(path, "rb") as handle:
                data = handle.read(RASTER_MAX_BYTES + 1)  # intake refuses one over its cap
        except OSError:
            return _error("image_disk_unreadable", f"WIMI could not read image {media_id}.")
        checked = intake(data, source_kind="disk", declared_name=path.name)
        return checked, {"kind": "wimi", "media_id": str(media_id)}, {
            "_caption": media.caption}

    def _disk_image(session, value, folders):
        from app.browser_control import FILE_READ_ACTION
        from app.image_intake import check_disk_path, intake, path_is_within, read_disk_image
        from mcp_tools.images import (
            FILE_REFUSALS, STDIO_UNTRUSTED_MESSAGE, _driver, _offer_trust,
        )
        disk = check_disk_path(value, ctx.app_data_dir)
        real = disk.real
        answer = "trusted"
        if not any(path_is_within(real, folder) for folder in folders):
            if ctx.transport == "stdio":
                return _error("not_trusted", STDIO_UNTRUSTED_MESSAGE.format(path=real))
            driver = _driver(ctx)
            asker = None
            if driver is not None:
                from mcp_tools.pane_access import access_for
                asker = access_for(ctx, mcp, driver, touches_pane=False)
            confirmations = getattr(asker, "confirmations", None)
            if confirmations is None:
                answer = "no_panel"
            elif asker.stopped:
                answer = "stopped"
            else:
                extra: Dict[str, Any] = {}
                if _offer_trust(disk.folder, folders):
                    extra["folder"] = disk.folder
                answer = confirmations.request(
                    action=FILE_READ_ACTION, label=os.path.basename(real), host="",
                    text=real, wait_forever=True, extra=extra)
            if answer not in ("allow", "allow_trust"):
                code, message = FILE_REFUSALS.get(answer, FILE_REFUSALS["no_panel"])
                return _error(code, message.format(path=real))
        try:
            data = read_disk_image(disk)
        except OSError:
            return _error("image_disk_unreadable", f"WIMI could not read {real}.")
        checked = intake(data, source_kind="disk", declared_name=os.path.basename(real))
        extra_reply: Dict[str, Any] = {"path": real, "asked": answer != "trusted"}
        if answer == "allow_trust":
            extra_reply["trusted_folder"] = disk.folder
        return checked, {"kind": "disk", "path": real}, extra_reply

    def _bank_image(access, source, value, flags):
        from app.image_intake import intake
        from mcp_tools.images import COPY_OFF_MESSAGE, PANE_STOPPED_MESSAGE, _driver
        from mcp_tools.pane_access import OUTSIDE_STOPPED_MESSAGE, PANE_TRANSPORTS, access_for
        if ctx.transport not in PANE_TRANSPORTS:
            return _error("pane_not_available", (
                "This server has no question bank pane: an image on the bank page "
                "can be copied only while WIMI is open (the SSE or Streamable HTTP "
                "address in WIMI's Settings, MCP Server)."))
        if not flags.get("control"):
            return _error("browser_control_off", COPY_OFF_MESSAGE)
        driver = _driver(ctx)
        if driver is None or not hasattr(driver, "fetch_bank_image"):
            return _error("pane_not_available", "This WIMI has no question bank pane.")
        pane = access_for(ctx, mcp, driver)
        if pane.stopped:
            return _error("stopped", OUTSIDE_STOPPED_MESSAGE if pane.is_outside
                          else PANE_STOPPED_MESSAGE)
        args = ({"ref": str(value)[:40]} if source == "bank_ref"
                else {"selector": str(value)[:500]})
        with pane.acting():
            fetched = driver.fetch_bank_image(args)
        if not fetched.get("ok"):
            return _error(fetched.get("code") or "refused",
                          fetched.get("message") or "The image could not be copied.")
        host = str(fetched.get("host") or "")
        checked = intake(fetched.get("data") or b"", source_kind="page",
                         declared_name=fetched.get("name") or "image")
        return checked, {"kind": "page", "host": host}, {"host": host,
                                                        "via": fetched.get("via") or "page"}

    @proposing_tool(mcp, name="anki_delete_media_file", description=(
        "Delete one file from the student's Anki media folder (anki_list_media "
        "lists them). Always asks the student first, saying how many notes "
        "still name the file (their cards would show a missing file), and "
        "cannot be undone from WIMI."))
    def anki_delete_media_file(context: Context, filename: str,
                               rationale: Optional[str] = None) -> str:
        session, access, refused = _gate(ctx, mcp, context, "anki_delete_media_file")
        if refused:
            return refused
        return file("anki_delete_media_file", "anki.delete_media_file",
                    {"filename": filename}, session=session, access=access,
                    rationale=rationale, summarise=False)
