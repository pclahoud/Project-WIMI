"""Images an app sends, images WIMI already has, and image files on this
computer (#1153 Waves 3 and 4), and images on the question bank page
(Wave 5).

``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section 3, sources 2, 3 and 4.
All four tools are on every transport, stdio included:

* ``list_images(query?, subject_id?)`` -- a read: the profile's images by
  metadata (name, caption, type, size, how many entries each is on), never
  bytes, in the usual envelope. Through ``search_media`` /
  ``get_media_by_subject`` and ``count_media_entries``, the methods Browse
  Existing Images and the caption card read.
* ``propose_image_attach(media_id, entry_id | entry_proposal_id)`` --
  source 4: files ``media.attach``. Undo takes the image off that entry
  and nothing else.
* ``add_image_to_entry(entry_id | entry_proposal_id, data_base64 | svg)``
  -- source 2: new bytes, sent in the call (base64) or, for a drawing the
  model makes, as SVG text, which costs a third of its base64. Files
  ``media.add``.
* ``add_image_file_to_entry(path, entry_id | entry_proposal_id)`` --
  source 3 (Wave 4): a file on this computer, by its full path. Files
  ``media.add``.

**Every add runs in one order, so nothing is written for a call that will
be refused:** the run, the write switch, then the entry, then the bytes,
then ``app.image_intake.intake`` (type from the bytes, decoded, size caps,
SVG sanitised), then the file is saved (``ServerContext.media``'s ``save``:
the window's own ``MediaManager``, or on stdio one of this process's), then
``proposals.propose``. A change that goes stale or fails has its file
removed (``release``); a call refused after the save (the switch turned off
in between, an entry proposal that is no longer live) has its file
discarded. A pending change (stdio, which has no window) keeps its file
in the profile's media folder, where ``media.add``'s ``ready`` finds it
when the student accepts it.

**A file on this computer.** The owner chose "ask each time, with a trust
this directory" (#1153 comment 15330). ``app.image_intake.check_disk_path``
refuses a relative path, a missing file, a resolved name that is not an
image, a file inside WIMI's data folder and one over the cap BEFORE anybody
is asked. A path inside a folder the student trusted
(``get_trusted_image_folders``, compared with realpath on both sides, so a
symlink cannot lead out) is read without asking. Any other is asked about
where the panel's or the client's other questions are asked
(``pane_access.access_for`` with ``touches_pane=False``, so the ask does not
count as reading the pane), with no time limit; only Allow, or *Allow, and
trust this folder*, reads it. stdio has nobody to ask, so an untrusted path
is refused there (the owner's answer 1 on the plan). The file is read with
``read_disk_image`` (realpath checked again, ``fstat``, at most the cap plus
one byte) and then follows the same order as source 2.

**In a loop run (#1102)** every add is refused while the run records
metadata only (owner, #1153 comment 15753: "Treat images like text"),
before any file is asked about or read; ``propose`` refuses an add or an
attach again (``proposals.loop_run_refusal``).

**An image on the question bank page (source 1, Wave 5).** Two more tools,
registered only on a transport with a window (``PANE_TRANSPORTS``: the
panel and the in-app server, never stdio, which has no pane):

* ``bank_list_images(limit?)`` -- a read of the pane's current tab, behind
  the reading switch (m052) like ``read_bank_page``: each visible ``<img>``
  with a ref (``i<list>-<n>``), its alt text, its size and its host and path
  (never the query string). The student sees "WIMI listed the images on
  the page at <host>".
* ``add_bank_image_to_entry(ref | selector, entry_id | entry_proposal_id)``
  -- the run, the write switch and the entry first, then the control switch
  (m053, since fetching is a request made with the student's session), then
  the pane fetches the image in the page (``BrowserPaneController.
  fetch_page_image``), falling back to the pane's own download for another
  site's image the page may not fetch (owner's answer 2 on the plan). Then
  the same intake, save and ``media.add`` as every other source, with
  ``source: {kind: 'page', host}``; the card and the image's bubble say
  *Copied from the question bank by the assistant. Check it.* (owner,
  #1153 comment 15782). The student sees "WIMI copied an image from <host>
  to an entry".

A stdio client may leave at most :data:`STDIO_PENDING_CAP` image changes
waiting per profile, so a client with no window cannot fill the media
folder. The reply never carries bytes: ``propose``'s body plus ``image``
(type, size in pixels and bytes, what sanitising removed) and a ``notice``.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

import anyio
from mcp.server.fastmcp import Context, FastMCP

from mcp_tools._common import call
from mcp_tools._paging import dump, page_of
from mcp_tools.context import ProfileUnavailable, ServerContext, open_served_profile
from mcp_tools.pane_access import OUTSIDE_STOPPED_MESSAGE, PANE_TRANSPORTS, access_for
from mcp_tools.proposals import (
    WRITES_OFF_MESSAGE, _error, _who, batches_for, propose, proposing_tool, session_of,
)

__all__ = ["TOOL_NAMES", "WRITE_TOOL_NAMES", "PANE_TOOL_NAMES", "STDIO_PENDING_CAP",
           "register"]

logger = logging.getLogger(__name__)

ADD_TOOL = "add_image_to_entry"
FILE_TOOL = "add_image_file_to_entry"
ATTACH_TOOL = "propose_image_attach"
LIST_TOOL = "list_images"
#: The tools that change something (the read sweeps leave them out).
WRITE_TOOL_NAMES = (ATTACH_TOOL, ADD_TOOL, FILE_TOOL)
#: The tools on every transport, stdio included.
TOOL_NAMES = (LIST_TOOL,) + WRITE_TOOL_NAMES
#: Source 1 (#1153 Wave 5): the question bank pane's images. Registered only
#: on a transport with a window (``pane_access.PANE_TRANSPORTS``), never on
#: stdio, which has no pane; so they are not in TOOL_NAMES.
BANK_LIST_TOOL = "bank_list_images"
BANK_ADD_TOOL = "add_bank_image_to_entry"
PANE_TOOL_NAMES = (BANK_LIST_TOOL, BANK_ADD_TOOL)

#: How many ``media.add`` changes a server with no window may leave waiting
#: in one profile before the next is refused.
STDIO_PENDING_CAP = 20

#: How many images ``list_images`` looks through for one answer.
_LIST_SCAN = 100_000

STDIO_CAP_MESSAGE = (
    "Nothing was added. {count} images from assistants are already waiting "
    "for the student on WIMI's Assistant changes page, and a server started "
    "with --mcp-server may leave at most {cap}. Ask the student to accept or "
    "reject them first, or use the SSE or Streamable HTTP address in WIMI's "
    "Settings, MCP Server, where WIMI adds an image at once.")

#: A file outside every trusted folder, asked for over stdio (the owner's
#: answer 1 on the plan: refused, and the reply says where it can be done).
STDIO_UNTRUSTED_MESSAGE = (
    "WIMI did not read {path}: it is not in a folder the student trusted, and "
    "a server started with --mcp-server has no window to ask them in. Use "
    "the SSE or Streamable HTTP address in WIMI's Settings, MCP Server, "
    "where WIMI asks the student and their answer can trust the folder. "
    "Settings, Assistant lists the folders they trusted.")

#: What each answer other than Allow means for a file read, as (code, text).
FILE_REFUSALS = {
    "deny": ("not_allowed", "The student chose Don't, so WIMI did not read {path}. "
                            "Do not try another way to read it; ask them instead."),
    "stopped": ("stopped", "The student stopped it, so WIMI did not read {path}."),
    "no_panel": ("no_one_to_ask", "WIMI could not ask the student, so it did not "
                                  "read {path}."),
    "timeout": ("not_answered", "The student did not answer, so WIMI did not "
                                "read {path}."),
}

#: How many folders WIMI trusts at most (``add_trusted_image_folder``'s).
_TRUSTED_FOLDERS_MAX = 50

#: The kind of image a reply names, by type.
_KIND = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF",
         "image/webp": "WebP", "image/bmp": "BMP", "image/svg+xml": "SVG"}


class _StdlibLogger:
    """What ``MediaManager`` reports thumbnail failures to on stdio, which
    builds no ``ErrorLogger`` (``app.main._run_mcp_server``): the standard
    library's logging, never stdout, which carries the protocol."""

    def __init__(self):
        self._log = logging.getLogger("mcp_tools.images.media")

    def warning(self, message, **_kw):
        self._log.warning("%s", message)

    def error(self, message, **_kw):
        self._log.error("%s", message)

    def info(self, message, **_kw):
        self._log.info("%s", message)


def _local_media(ctx: ServerContext):
    """``media(action, args)`` for a server with no window: a
    ``MediaManager`` for the served profile, in this process, in the same
    folder the GUI's uses (``MasterDatabase.media_dir_for``'s rule)."""
    def run(action: str, args: dict) -> dict:
        from app.assistant.media_release import media_op
        from app.media_manager import MediaManager
        with open_served_profile(ctx) as (served, db):
            manager = MediaManager(base_path=ctx.app_data_dir, user_id=served.user_id,
                                   username=served.username, error_logger=_StdlibLogger())
            return media_op(db, manager, action, args)
    return run


def _media_hop(ctx: ServerContext):
    return ctx.media if ctx.media is not None else _local_media(ctx)


def _hop(ctx: ServerContext, action: str, args: dict) -> dict:
    try:
        return _media_hop(ctx)(action, args) or {}
    except Exception as exc:  # noqa: BLE001 - the tool must answer
        logger.warning("assistant image %s: %s", action, type(exc).__name__)
        return {"ok": False, "code": "media_failed",
                "message": "WIMI could not store the image just now."}


def _image_item(db, m) -> dict:
    return {
        "id": m.id,
        "name": m.user_filename or m.original_filename,
        "caption": m.caption,
        "mime_type": m.mime_type,
        "bytes": m.file_size_bytes,
        "entry_count": db.count_media_entries(m.id),
        "linked_subject_ids": m.linked_subject_ids or [],
        "updated_at": m.updated_at,
    }


def _entry_check(db, entry_id, entry_proposal_id) -> Optional[str]:
    """A sentence refusing the target entry, or None when it may be used.
    ``media.add``'s own validation (``_entry_target``) is the rule; it runs
    here first so nothing is saved for an entry that is not there."""
    from database.exceptions import ValidationError
    from database.proposal_ops_media import _entry_target
    try:
        _entry_target(db, {"entry_id": entry_id, "entry_proposal_id": entry_proposal_id})
    except ValidationError as exc:
        return str(exc)
    return None


def _pending_adds(db) -> int:
    """How many assistant image files wait for the student: ``media.add``'s,
    and since #1203 Wave 4 ``anki.add_image_to_note``'s, which keep a WIMI
    copy until they are made (one cap for both, #1153's)."""
    row = db.fetchone("SELECT COUNT(*) AS n FROM assistant_proposals"
                      " WHERE op IN ('media.add', 'anki.add_image_to_note')"
                      " AND status = 'pending'")
    return int(row["n"]) if row else 0


def _batch_of(ctx: ServerContext, proposal_id: Optional[int]) -> Optional[int]:
    if proposal_id is None:
        return None
    try:
        with open_served_profile(ctx) as (_served, db):
            row = db.fetchone("SELECT batch_id FROM assistant_proposals WHERE id = ?",
                              (proposal_id,))
            return row["batch_id"] if row else None
    except Exception:  # noqa: BLE001 - propose() reports the real problem
        return None


def _notice(intake, entry_id, entry_proposal_id) -> str:
    size = f", {intake.width} x {intake.height}" if intake.width and intake.height else ""
    where = (f"entry {entry_id}" if entry_id is not None
             else "the entry this conversation adds")
    return f"An image ({_KIND.get(intake.mime_type, 'image')}{size}) for {where}."


def _run_refusal(ctx: ServerContext) -> Optional[str]:
    """An error reply when this call is a question of a loop run that
    records metadata only (#1153 comment 15753), or None."""
    scope = ctx.loop_run
    if scope is None or getattr(scope, "collect_mode", "metadata") == "with_text":
        return None
    from mcp_tools.proposals import METADATA_ONLY_CODE, METADATA_ONLY_IMAGE_MESSAGE
    return _error(METADATA_ONLY_CODE, METADATA_ONLY_IMAGE_MESSAGE)


def _check_target(ctx: ServerContext, entry_id, entry_proposal_id,
                  read=None, session=None) -> Optional[str]:
    """Steps 1 and 2 of every add, before any byte is read: the run, the
    write switch, the entry and the stdio cap. An error reply, or None.
    ``read(db)`` runs on the same connection once everything passed (the
    trusted folders, for a file). ``session`` is the call's MCP session: in
    a run, it must have read the page first (#1198), checked here so a
    refused add saves no file."""
    from database.exceptions import ProfileSchemaMismatchError
    from mcp_tools.proposals import page_read_refusal
    refused = _run_refusal(ctx)
    if refused:
        return refused
    unread = page_read_refusal(ctx, session)
    if unread is not None:
        return _error(*unread)
    try:
        with open_served_profile(ctx) as (served, db):
            if not db.is_mcp_write_enabled():
                return _error("writes_off", WRITES_OFF_MESSAGE, profile=served.username)
            refusal = _entry_check(db, entry_id, entry_proposal_id)
            if refusal:
                return _error("proposal_refused", refusal)
            if ctx.apply is None:
                waiting = _pending_adds(db)
                if waiting >= STDIO_PENDING_CAP:
                    return _error("too_many_waiting", STDIO_CAP_MESSAGE.format(
                        count=waiting, cap=STDIO_PENDING_CAP))
            if read is not None:
                read(db)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    return None


def _driver(ctx: ServerContext):
    source = ctx.screen
    if source is None:
        return None
    try:
        return source() if callable(source) else source
    except Exception:  # noqa: BLE001 - no driver is nobody to ask
        return None


def _offer_trust(folder: str, trusted: list) -> bool:
    """Whether *Allow, and trust this folder* is offered for ``folder``:
    never for a filesystem root or the home folder itself, which
    ``add_trusted_image_folder`` refuses, nor once the list is full."""
    home = os.path.realpath(os.path.expanduser("~"))
    if os.path.dirname(folder) == folder:
        return False
    if os.path.normcase(folder) == os.path.normcase(home):
        return False
    return len(trusted) < _TRUSTED_FOLDERS_MAX


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the image tools to ``mcp``."""
    batches = batches_for(ctx)

    @mcp.tool()
    def list_images(query: Optional[str] = None, subject_id: Optional[int] = None,
                    limit: Optional[int] = None, offset: Optional[int] = None) -> str:
        """The images WIMI already has in this profile, newest change first:
        id, name, caption, type, size and how many entries each is on.
        query matches the name or the caption; subject_id lists the images
        linked to that subject. Never the pictures themselves. Put one on
        another entry with propose_image_attach."""
        def run(db):
            if subject_id is not None:
                found = db.get_media_by_subject(int(subject_id), limit=_LIST_SCAN)
                wanted = (query or "").strip().lower()
                if wanted:
                    found = [m for m in found if any(
                        wanted in (v or "").lower() for v in
                        (m.user_filename, m.original_filename, m.caption))]
            else:
                found = db.search_media(query or "", limit=_LIST_SCAN)
            page = page_of(found, limit, offset)
            page["items"] = [_image_item(db, m) for m in page["items"]]
            return page
        return call(ctx, run)

    def _target(entry_id, entry_proposal_id, batch_id):
        """``(depends_on, batch_id)``: an image on an entry this
        conversation adds goes in that entry's batch, and its Undo comes
        first (``propose_content._built_on``'s rule, #1023)."""
        if entry_proposal_id is None:
            return None, batch_id
        return entry_proposal_id, (batch_id if batch_id is not None
                                   else _batch_of(ctx, entry_proposal_id))

    def _store_and_propose(checked, source: Dict[str, Any], *, entry_id,
                           entry_proposal_id, caption, rationale, batch_id,
                           session, extra: Optional[Dict[str, Any]] = None) -> str:
        """Steps 5 to 7 of every add: save the checked bytes as a media
        file, file ``media.add``, and remove a file no change will use."""
        # 5. Saved as a media file before the change is recorded.
        saved = _hop(ctx, "save", {"data": checked.data, "name": checked.name,
                                   "mime_type": checked.mime_type})
        if not saved.get("ok"):
            return _error(saved.get("code") or "media_failed",
                          saved.get("message") or "WIMI could not store the image.")
        file_uuid = saved["file_uuid"]

        # 6. The change.
        payload: Dict[str, Any] = {
            "file_uuid": file_uuid, "original_filename": checked.name,
            "mime_type": checked.mime_type, "file_size": len(checked.data),
            "sha256": checked.sha256, "source": source,
        }
        if checked.width:
            payload["width"] = checked.width
        if checked.height:
            payload["height"] = checked.height
        if entry_id is not None:
            payload["entry_id"] = entry_id
        if entry_proposal_id is not None:
            payload["entry_proposal_id"] = entry_proposal_id
        if caption is not None:
            payload["caption"] = caption
        depends_on, batch_id = _target(entry_id, entry_proposal_id, batch_id)
        text = propose(ctx, "media.add", payload, rationale=rationale,
                       batch_id=batch_id, depends_on_proposal_id=depends_on,
                       session=session, batches=batches)

        # 7. A file no change will use is removed.
        try:
            reply = json.loads(text)
        except (TypeError, ValueError):
            reply = {}
        proposal_id = reply.get("proposal_id")
        if proposal_id is None:
            _hop(ctx, "discard", {"file_uuid": file_uuid})
            return text
        if reply.get("status") not in ("applied", "pending"):
            _hop(ctx, "release", {"proposal_ids": [proposal_id]})
        reply["image"] = {"mime_type": checked.mime_type, "width": checked.width,
                          "height": checked.height, "bytes": len(checked.data),
                          "removed": dict(checked.removed)}
        reply["notice"] = _notice(checked, entry_id, entry_proposal_id)
        reply.update(extra or {})
        return dump(reply)

    @proposing_tool(mcp)
    def propose_image_attach(context: Context, media_id: int,
                             entry_id: Optional[int] = None,
                             entry_proposal_id: Optional[int] = None,
                             rationale: Optional[str] = None,
                             batch_id: Optional[int] = None) -> str:
        """Put an image WIMI already has (an id from list_images or
        get_entry_detail's media list) on one more entry, at once. Name the
        entry with entry_id, or entry_proposal_id for an entry you made in
        this conversation. WIMI marks it on that entry; the student can
        undo it, which takes it off that entry only. The image keeps its
        one caption on every entry it is on."""
        depends_on, batch_id = _target(entry_id, entry_proposal_id, batch_id)
        payload = {"media_id": media_id}
        if entry_id is not None:
            payload["entry_id"] = entry_id
        if entry_proposal_id is not None:
            payload["entry_proposal_id"] = entry_proposal_id
        return propose(ctx, "media.attach", payload, rationale=rationale,
                       batch_id=batch_id, depends_on_proposal_id=depends_on,
                       session=session_of(context), batches=batches)

    @proposing_tool(mcp)
    def add_image_to_entry(context: Context,
                           entry_id: Optional[int] = None,
                           entry_proposal_id: Optional[int] = None,
                           data_base64: Optional[str] = None,
                           svg: Optional[str] = None,
                           filename: Optional[str] = None,
                           caption: Optional[str] = None,
                           rationale: Optional[str] = None,
                           batch_id: Optional[int] = None) -> str:
        """Add a new image to an entry, at once. Send exactly one of:
        data_base64, a PNG, JPEG, GIF, WebP or BMP image as base64 (5 MB at
        most), or svg, an SVG drawing as text (1 MB at most; for a diagram
        you draw, use svg, never base64). WIMI checks the image from its
        bytes, removes scripts and outside links from an SVG, stores it,
        marks it on the entry for the student and keeps an undo. Name the
        entry with entry_id, or entry_proposal_id for an entry you made in
        this conversation. caption is the image's one caption (its alt
        text). For an image WIMI already has, use propose_image_attach;
        for a file on this computer, add_image_file_to_entry."""
        from app.image_intake import IntakeError, decode_client_base64, intake

        session = session_of(context)
        # 1-2. The run, the switch and the entry, before any byte is read.
        refused = _check_target(ctx, entry_id, entry_proposal_id, session=session)
        if refused:
            return refused

        # 3. The bytes.
        if (data_base64 is None) == (svg is None):
            return _error("bad_argument",
                          "Send exactly one of data_base64 (an image as base64) "
                          "or svg (an SVG drawing as text).")
        try:
            data = (decode_client_base64(data_base64) if data_base64 is not None
                    else svg.encode("utf-8"))
            # 4. The checks: type from the bytes, decoded, capped, sanitised.
            checked = intake(data, source_kind="client",
                             declared_name=filename or ("drawing.svg" if svg is not None else ""))
        except IntakeError as exc:
            return _error(f"image_{exc.code}", exc.message)
        except (AttributeError, UnicodeError):
            return _error("bad_argument", "svg must be the SVG's text.")

        client = ("The assistant panel" if ctx.origin_kind == "panel"
                  else _who(session).get("client"))
        source: Dict[str, Any] = {"kind": "client"}
        if client:
            source["client"] = client
        return _store_and_propose(checked, source, entry_id=entry_id,
                                  entry_proposal_id=entry_proposal_id, caption=caption,
                                  rationale=rationale, batch_id=batch_id, session=session)

    @proposing_tool(mcp)
    def add_image_file_to_entry(context: Context, path: str,
                                entry_id: Optional[int] = None,
                                entry_proposal_id: Optional[int] = None,
                                caption: Optional[str] = None,
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        """Add an image file on this computer to an entry, at once: give its
        full path (a PNG, JPEG, GIF, WebP, BMP or SVG file; 10 MB at most,
        1 MB for an SVG). Unless the file is in a folder the student
        trusted, WIMI asks them first and reads nothing until they allow
        it; their answer may trust the folder. WIMI then checks the image
        from its bytes, stores it, marks it on the entry and keeps an undo.
        Name the entry with entry_id, or entry_proposal_id for an entry you
        made in this conversation. caption is the image's one caption."""
        from app.browser_control import FILE_READ_ACTION
        from app.image_intake import (
            IntakeError, check_disk_path, intake, path_is_within, read_disk_image,
        )

        session = session_of(context)
        # 1-2. The run, the switch and the entry; and the trusted folders.
        folders: list = []
        refused = _check_target(
            ctx, entry_id, entry_proposal_id,
            read=lambda db: folders.extend(db.get_trusted_image_folders()),
            session=session)
        if refused:
            return refused
        # The path's own checks, before anybody is asked about it.
        try:
            disk = check_disk_path(path, ctx.app_data_dir)
        except IntakeError as exc:
            return _error(f"image_{exc.code}", exc.message)
        real = disk.real
        trusted = any(path_is_within(real, folder) for folder in folders)

        # 3a. Ask, unless the file is in a trusted folder.
        answer = "trusted"
        if not trusted:
            if ctx.transport == "stdio":
                return _error("not_trusted", STDIO_UNTRUSTED_MESSAGE.format(path=real))
            driver = _driver(ctx)
            access = None
            if driver is not None:
                from mcp_tools.pane_access import access_for
                access = access_for(ctx, mcp, driver, touches_pane=False)
            confirmations = getattr(access, "confirmations", None)
            if confirmations is None:
                answer = "no_panel"
            elif access.stopped:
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

        # 3b-4. Read it (realpath again, fstat, at most the cap plus one
        # byte) and check it as every other image is checked.
        try:
            data = read_disk_image(disk)
            checked = intake(data, source_kind="disk", declared_name=os.path.basename(real))
        except IntakeError as exc:
            return _error(f"image_{exc.code}", exc.message)
        except OSError:
            return _error("image_disk_unreadable", f"WIMI could not read {real}.")

        extra_reply: Dict[str, Any] = {"path": real, "asked": answer != "trusted"}
        if answer == "allow_trust":
            extra_reply["trusted_folder"] = disk.folder
        return _store_and_propose(checked, {"kind": "disk", "path": real},
                                  entry_id=entry_id, entry_proposal_id=entry_proposal_id,
                                  caption=caption, rationale=rationale, batch_id=batch_id,
                                  session=session, extra=extra_reply)

    # -- source 1: an image on the question bank page (#1153 Wave 5) ----------
    if ctx.transport not in PANE_TRANSPORTS:
        return

    @mcp.tool(name=BANK_LIST_TOOL, description=(
        "List the images on the page open in WIMI's question bank pane (the "
        "browser beside the app): for each visible <img>, a ref (like i1-3), "
        "its alt text, its size in pixels and where it is loaded from (host "
        "and path only). Never the pictures themselves. Copy one onto an "
        "entry with add_bank_image_to_entry(ref=...). Changes nothing. "
        "Behind the same switch as read_bank_page (\"Let WIMI read the "
        "question bank page\" in Settings, WIMI) and refused for the same "
        "tabs; the student sees each list. limit lists fewer (at most 100)."))
    async def bank_list_images(limit: Optional[int] = None) -> str:
        gated = _pane_gate(ctx, mcp, "list_bank_images")
        if isinstance(gated, str):
            return gated
        driver, access = gated

        def read():
            with access.acting():
                return driver.list_bank_images()
        result = await anyio.to_thread.run_sync(read)
        if not result.get("ok"):
            return _error(result.get("code") or "refused",
                          result.get("message") or "The page could not be read.")
        reply = dump(images_reply(result, limit))
        access.record(BANK_LIST_TOOL, reply)
        return reply

    @proposing_tool(mcp, name=BANK_ADD_TOOL, description=(
        "Copy an image on the page open in WIMI's question bank pane onto an "
        "entry, at once. Give ref (from bank_list_images, or a bank_snapshot "
        "ref that is an image) or selector (CSS, the first visible match), "
        "and the entry: entry_id, or entry_proposal_id for an entry you made "
        "in this conversation. WIMI fetches the image with the student's "
        "own sign-in in the pane (nothing is screenshotted), checks it from "
        "its bytes (PNG, JPEG, GIF, WebP, BMP or SVG; 10 MB at most), stores "
        "it, marks it on the entry as copied from the question bank and "
        "keeps an undo. caption is the image's one caption. Needs \"Let "
        "WIMI control the question bank page\" and changing things both on; "
        "the student sees each copy. In a run that records metadata only, "
        "no image is copied."))
    def add_bank_image_to_entry(context: Context,
                                ref: Optional[str] = None,
                                selector: Optional[str] = None,
                                entry_id: Optional[int] = None,
                                entry_proposal_id: Optional[int] = None,
                                caption: Optional[str] = None,
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        from app.image_intake import IntakeError, intake

        session = session_of(context)
        if (ref in (None, "")) == (selector in (None, "")):
            return _error("one_target",
                          "Give exactly one of ref (from bank_list_images) or selector.")
        # 1-2. The run, the write switch and the entry, then the control
        # switch: nothing is asked of the page for a call that is refused.
        flags: Dict[str, Any] = {}
        refused = _check_target(
            ctx, entry_id, entry_proposal_id,
            read=lambda db: flags.update(control=db.is_browser_control_enabled()),
            session=session)
        if refused:
            return refused
        if not flags.get("control"):
            return _error("browser_control_off", COPY_OFF_MESSAGE)
        driver = _driver(ctx)
        if driver is None or not hasattr(driver, "fetch_bank_image"):
            return _error("pane_not_available", "This WIMI has no question bank pane.")
        access = access_for(ctx, mcp, driver)
        if access.stopped:
            return _error("stopped", OUTSIDE_STOPPED_MESSAGE if access.is_outside
                          else PANE_STOPPED_MESSAGE)

        # 3. The bytes, fetched in the pane with the student's own session.
        args = ({"ref": str(ref)[:40]} if ref not in (None, "")
                else {"selector": str(selector)[:500]})
        with access.acting():
            fetched = driver.fetch_bank_image(args)
        if not fetched.get("ok"):
            return _error(fetched.get("code") or "refused",
                          fetched.get("message") or "The image could not be copied.")
        host = str(fetched.get("host") or "")
        # 4. The checks, as for every other image.
        try:
            checked = intake(fetched.get("data") or b"", source_kind="page",
                             declared_name=fetched.get("name") or "image")
        except IntakeError as exc:
            return _error(f"image_{exc.code}", exc.message)
        # 5-7. Saved, the change filed, a file no change uses removed.
        text = _store_and_propose(
            checked, {"kind": "page", "host": host}, entry_id=entry_id,
            entry_proposal_id=entry_proposal_id, caption=caption, rationale=rationale,
            batch_id=batch_id, session=session,
            extra={"host": host, "via": fetched.get("via") or "page"})
        access.record(BANK_ADD_TOOL, text)
        return text


#: Copying an image off the bank page with the control switch off.
COPY_OFF_MESSAGE = (
    "Copying an image off the question bank page is part of controlling it, "
    "which is off. The student can turn it on with the \"Control the bank "
    "page\" switch beside Send in WIMI's panel, or in WIMI's Settings, under "
    "WIMI: \"Let WIMI control the question bank page\". Until then, ask them "
    "to save the image and use add_image_file_to_entry.")

#: The panel's Stop, as the bank tools say it.
PANE_STOPPED_MESSAGE = ("The student pressed Stop, so the assistant did nothing more "
                        "in the question bank page this turn.")


def images_reply(result: Dict[str, Any], limit: Optional[int] = None) -> Dict[str, Any]:
    """``bank_list_images``'s reply: the page's host and title and its
    images, at most ``limit``, cut from the end until the reply is under the
    40 KB cap. ``total`` is how many visible images the page has."""
    from mcp_tools._paging import MAX_REPLY_BYTES, reply_bytes
    items = list(result.get("items") or [])
    try:
        wanted = int(limit) if limit not in (None, "") else len(items)
    except (TypeError, ValueError):
        wanted = len(items)
    items = items[:max(0, wanted)]
    out: Dict[str, Any] = {"kind": "bank_images", "host": result.get("host") or "",
                           "title": str(result.get("title") or "")[:300],
                           "total": int(result.get("total") or 0), "items": items}
    while out["items"] and reply_bytes(out) > MAX_REPLY_BYTES:
        out["items"].pop()
    if len(out["items"]) < out["total"]:
        out["listed"] = len(out["items"])
    out["next"] = ("Copy one onto an entry with add_bank_image_to_entry and its "
                   "ref. A ref is good until the page changes or you list again."
                   if out["items"] else "The page shows no images.")
    return out


def _pane_gate(ctx: ServerContext, mcp, method: str):
    """The reading switch (m052), then the window, then Stop:
    ``(driver, access)`` or the refusal to return."""
    from database.exceptions import ProfileSchemaMismatchError
    from mcp_tools.bank_page import BANK_READ_OFF_MESSAGE
    try:
        with open_served_profile(ctx) as (_served, db):
            enabled = db.is_bank_page_read_enabled()
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    if not enabled:
        return _error("bank_read_off", BANK_READ_OFF_MESSAGE)
    driver = _driver(ctx)
    if driver is None or not hasattr(driver, method):
        return _error("pane_not_available", "This WIMI has no question bank pane to read.")
    access = access_for(ctx, mcp, driver)
    if access.stopped:
        return _error("stopped", OUTSIDE_STOPPED_MESSAGE if access.is_outside
                      else PANE_STOPPED_MESSAGE)
    return driver, access
