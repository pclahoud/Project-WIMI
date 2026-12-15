"""The subject-tree import format, for a model writing an import file (#1023).

``propose_import`` takes a file in WIMI's import format, and until #1023 no
tool said what that format is, so a model building an exam from its outline
had to guess the JSON and learned it was wrong only when the preview
refused it.

The text is the Import Format Guide itself, read from the copy embedded in
``tree_editor.html``. That copy is what the tree editor's help modal renders,
it ships in every build (a frozen build ships no ``docs/``), and
``scripts/check_import_guide_sync.py`` keeps it equal to
``docs/examples/subject_tree_import_format.md``. Nothing here is a second
copy that could drift.

The guide is served one ``##`` section at a time, because the whole of it is
over the 40 KB reply cap; every section is far under it
(``test_every_section_fits_in_one_reply``).

**The session import format (#1107)** is served the same way by
``get_session_import_format``: the Session Import Format Guide, read from
its generated copy in ``session_setup.html`` and kept equal to
``docs/examples/session_import_format.md`` by the same gate. It is the file
``propose_session_import`` takes.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from mcp.server.fastmcp import Context

from mcp_tools._paging import dump

__all__ = ["register", "guide_text", "session_guide_text", "sections", "TOOL_NAMES"]

TOOL_NAMES = ("get_import_format", "get_session_import_format")

#: The embed's landmarks, as ``scripts/check_import_guide_sync.py`` writes them.
EMBED_OPEN = '<script type="text/markdown" id="import-help-source">'
EMBED_CLOSE = "</script>"
SESSION_EMBED_OPEN = '<script type="text/markdown" id="session-import-help-source">'

#: Read first when building an exam from an outline.
START_WITH = ("File structure", "The whole-exam form: one file, every dimension",
              "Subject structure", "Weight semantics", "Aliases", "Examples")


def _web_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "web"
    return Path(__file__).resolve().parent.parent / "web"


def _embedded(web_dir: Optional[Path], page: str, embed_open: str) -> str:
    html = ((web_dir or _web_dir()) / "html" / page).read_text(encoding="utf-8")
    start = html.find(embed_open)
    if start == -1:
        raise LookupError(f"the import guide is not in {page}")
    body_start = start + len(embed_open)
    end = html.find(EMBED_CLOSE, body_start)
    return html[body_start:end].strip("\n").rstrip()


def guide_text(web_dir: Optional[Path] = None) -> str:
    """The subject-tree import guide (#1023)."""
    return _embedded(web_dir, "tree_editor.html", EMBED_OPEN)


def session_guide_text(web_dir: Optional[Path] = None) -> str:
    """The session import guide (#1107)."""
    return _embedded(web_dir, "session_setup.html", SESSION_EMBED_OPEN)


def sections(text: str) -> List[Tuple[str, str]]:
    """``(title, text)`` per ``##`` section, the title without the hashes.
    Headings inside fenced code are not headings."""
    out: List[Tuple[str, List[str]]] = []
    fenced = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        match = None if fenced else re.match(r"^## (.+)$", line)
        if match:
            out.append((match.group(1).strip(), [line]))
        elif out:
            out[-1][1].append(line)
    return [(title, "\n".join(lines).strip()) for title, lines in out]


def _find(found: List[Tuple[str, str]], wanted: str) -> Optional[Tuple[str, str]]:
    key = wanted.strip().strip("#").strip().lower()
    for title, body in found:
        if title.lower() == key:
            return title, body
    for title, body in found:
        if key and key in title.lower():
            return title, body
    return None


def import_format(section: Optional[str] = None, web_dir: Optional[Path] = None) -> Dict:
    found = sections(guide_text(web_dir))
    titles = [title for title, _ in found]
    if not section:
        return {
            "sections": titles,
            "start_with": [t for t in START_WITH if t in titles],
            "how_to_use": (
                "Call get_import_format(section) for each section you need; "
                "each is under the reply limit. For a new exam from its "
                "outline: propose_exam first, then propose_import with "
                "exam_proposal_id and the file. Copy weights exactly as the "
                "outline gives them and never invent one."),
        }
    hit = _find(found, section)
    if hit is None:
        return {"error": "unknown_section",
                "message": f"The guide has no section called {section!r}.",
                "sections": titles}
    return {"section": hit[0], "text": hit[1]}


#: The note ``get_session_import_format`` leaves on its MCP session, which
#: ``propose_session_import`` requires (#1193 Wave 7).
SESSION_FORMAT_READ = ("session_import_format_read",)

#: Read first when proposing a session import (#1107).
SESSION_START_WITH = ("What an import makes", "File structure", "Entry fields",
                      "Field mapping", "A session import by an assistant")


def session_import_format(section: Optional[str] = None,
                          web_dir: Optional[Path] = None) -> Dict:
    found = sections(session_guide_text(web_dir))
    titles = [title for title, _ in found]
    if not section:
        return {
            "sections": titles,
            "start_with": [t for t in SESSION_START_WITH if t in titles],
            "how_to_use": (
                "Call get_session_import_format(section) for each section you "
                "need; each is under the reply limit. Then propose_session_import "
                "with the exam's id and the file's questions: it is ONE proposal "
                "the student checks and accepts in WIMI. Every question is saved "
                "as one the student got wrong, with no subject and no error type, "
                "so as a draft. A question's explanation and reflection are the "
                "student's own words, copied exactly."),
        }
    hit = _find(found, section)
    if hit is None:
        return {"error": "unknown_section",
                "message": f"The guide has no section called {section!r}.",
                "sections": titles}
    return {"section": hit[0], "text": hit[1]}


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_import_format(section: Optional[str] = None) -> str:
        """WIMI's subject-tree import format, the file propose_import takes.
        With no section: the list of sections and which to read first. With
        a section title: that section's text (JSON fields, weights, aliases,
        the whole-exam form, worked examples, the JSON Schema). Reading it
        changes nothing."""
        try:
            return dump(import_format(section))
        except (OSError, LookupError) as exc:
            return dump({"error": "guide_unavailable",
                         "message": f"WIMI could not read its import guide: {exc}"})

    from mcp_tools.proposals import notes_for, session_of
    notes = notes_for(ctx)

    @mcp.tool()
    def get_session_import_format(context: Context, section: Optional[str] = None) -> str:
        """WIMI's session import format, the file propose_session_import
        takes (a question bank's block of missed questions as JSON). With no
        section: the list of sections and which to read first. With a section
        title: that section's text (the file's keys, the entry fields a
        question can fill, field mapping, what is refused, how a proposal
        differs from the student's own import, examples). Reading it changes
        nothing. Read it before propose_session_import, which refuses a
        file until this conversation has read it."""
        try:
            found = session_import_format(section)
            if "error" not in found:
                # #1193 Wave 7: propose_session_import's prerequisite.
                notes.note(session_of(context), SESSION_FORMAT_READ)
            return dump(found)
        except (OSError, LookupError) as exc:
            return dump({"error": "guide_unavailable",
                         "message": f"WIMI could not read its session import guide: {exc}"})
