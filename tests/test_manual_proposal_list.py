"""Chapter 80's list of what an assistant can change covers every operation
an assistant can file (#1086).

The list is written for students, so it names things in plain words, not by
operation name. This test keeps a phrase per registered operation that the
*What an assistant can change* section must contain (it was *What an assistant
can propose* until #1117 Wave 5, when changes started being made at once), and asserts the phrase
table covers exactly the registered operations: a new operation fails here
until somebody adds its line to the chapter and its phrase below.

The list went stale once already: it grew only the #831 items while entries,
notes, subjects, weights, relations and captions (#984 Wave 4, #1031) were all
proposable and unlisted.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

CHAPTER = ROOT / "docs" / "manual" / "80_settings.md"

# Operation name -> a phrase the section must contain (case-insensitive).
PHRASES = {
    "plans.create_planned_session": "plans on your calendar",
    "plans.change_planned_session": "a change to a plan",
    "plans.remove_planned_session": "removing one",
    "goals.set_weekly_goal": "your weekly goal",
    "sessions.create_review_session": "review sessions",
    "sessions.change_review_session": "a change to one",
    "exams.create_exam": "a new exam",
    "exams.change_exam": "a change to an exam",
    "sources.create_question_source": "a new bank",
    "sources.change_question_source": "question banks",
    "settings.update_preferences": "settings that belong to your profile",
    "error_types.create_error_type": "a new type or group",
    "error_types.create_group": "a new type or group",
    "error_types.add_to_exam": "listing one on another exam",
    "error_types.remove_from_exam": "removing one from an exam",
    "entry.block_results": "a block of results",
    "bank.category_subjects": "remembered categories",
    "entry.create": "a new entry",
    "entry.update": "**entries:**",
    "note.create": "a new note",
    "note.update": "new text or subject tags for a note",
    "note.attach": "putting a note on another entry",
    "note.detach": "taking it off one",
    "note.delete": "deleting a note",
    "subject.create": "a new subject",
    "subject.rename": "a new name for one",
    "subject.move": "moving one under another parent",
    "subject.add_parent": "another parent for a subject",
    "subject.remove_parent": "taking a subject out from under one parent",
    "subject.archive": "archiving one",
    "subject.restore": "restoring an archive",
    "alias.create": "another name for a subject",
    "import.subjects": "importing a subject-tree file",
    "import.session": "a session import",
    "weight.set": "a subject's weight under one parent",
    "weight.range": "published weight range",
    "weight.rebalance": "rebalance siblings",
    "weight.batch": "several weights as one change",
    "relation.create": "a link between two subjects",
    "media.set_caption": "an image's caption",
    # #1153 Wave 3: mcp_tools.images files these two.
    "media.add": "a new image",
    "media.attach": "an image wimi already has",
    # #1159 Wave 4: the plan's three phrases; their chapter line landed in
    # #1159 Wave 5.
    "subject.set_level": "a subject's level",
    "levels.add": "a new level in an exam's list",
    "levels.remove": "removing a level",
    # #1203 Wave 3: the Anki changes. Their lines in chapter 80 landed in
    # #1203 Wave 7 (one owner of docs/manual/).
    "anki.suspend_cards": "suspending cards in anki",
    "anki.unsuspend_cards": "unsuspending cards in anki",
    "anki.move_cards": "moving cards to another deck",
    "anki.tag_notes": "tags on your anki notes",
    "anki.create_deck": "a new deck in anki",
    "anki.rename_deck": "renaming a deck",
    "anki.delete_deck": "deleting a deck",
    "anki.set_card_verdict": "whether an anki card is for a mistake",
    # #1203 Wave 5: deck options, scheduling and note types.
    "anki.set_deck_options": "a deck's options in anki",
    "anki.set_deck_options_rescheduling": "rescheduling every card",
    "anki.forget_cards": "resetting anki cards to new",
    "anki.set_due_date": "an anki card's due date",
    "anki.relearn_cards": "sending anki cards to relearning",
    "anki.set_ease_factors": "an anki card's ease",
    "anki.edit_note_type": "a change to an anki note type",
    "anki.create_note_type": "a new anki note type",
    "anki.create_note_type_without_undo": "creating an anki note type with no undo",
    "anki.remove_note_type_part": "removing a field or template from a note type",
    "anki.delete_note_type": "deleting an anki note type",
    # #1203 Wave 4: notes, text, images and media.
    "anki.add_notes": "new notes in anki",
    "anki.update_note": "changing an anki note",
    "anki.delete_notes": "deleting anki notes",
    "anki.add_image_to_note": "an image on an anki note",
    "anki.delete_media_file": "deleting a file from anki's media folder",
}

#: Operations a tool files whose line in chapter 80 belongs to a later
#: wave that owns ``docs/manual/`` (one owner, so two builders never
#: regenerate the same pages). Each maps to that wave. The chapter check
#: skips them, and ``test_awaiting_chapter_entries_are_still_absent``
#: makes an entry expire the moment its phrase reaches the chapter, so this
#: cannot outlive the wave that empties it. Empty since #1203 Wave 7, which
#: added the Anki operations' lines to the chapter (it was empty before that
#: since #1159 Wave 5).
AWAITING_CHAPTER: dict = {}

#: Operations registered before any tool can file them, so the chapter must
#: not list them yet: saying an assistant can do something no tool does would
#: be the manual running ahead of the app. Each maps to the wave that adds
#: its tool. ``test_nothing_here_is_filed_by_a_tool_yet`` makes an entry
#: expire. Empty since #1153 Wave 3, whose ``src/mcp_tools/images.py`` files
#: ``media.add`` and ``media.attach`` (#1153 Wave 1 registered them here).
NOT_YET_FILED: dict = {}


def _section() -> str:
    text = CHAPTER.read_text(encoding="utf-8")
    match = re.search(
        r"^### What an assistant can change\n(.*?)(?=^#{2,3} )",
        text, flags=re.MULTILINE | re.DOTALL)
    assert match, "chapter 80 has no 'What an assistant can change' section"
    return match.group(1).lower()


def test_the_phrase_table_covers_every_registered_operation():
    from database import proposal_ops
    proposal_ops.register_builtin_ops()
    registered = {name for name in proposal_ops.names()
                  if not proposal_ops.get(name).test_only}
    assert registered, "no operations registered; the comparison would be empty"
    assert set(NOT_YET_FILED) <= registered, "a NOT_YET_FILED entry names no operation"
    registered -= set(NOT_YET_FILED)
    missing = sorted(registered - set(PHRASES))
    extra = sorted(set(PHRASES) - registered)
    assert not missing, (
        f"operations with no line in chapter 80's list: {missing}. Add the "
        "line to docs/manual/80_settings.md and its phrase here.")
    assert not extra, f"phrases for operations that no longer exist: {extra}"


def test_every_operation_is_named_in_the_chapter():
    section = _section()
    absent = {op: phrase for op, phrase in PHRASES.items()
              if op not in AWAITING_CHAPTER and phrase.lower() not in section}
    assert not absent, f"chapter 80's propose list does not mention: {absent}"


def test_awaiting_chapter_entries_are_still_absent():
    """AWAITING_CHAPTER expires: once the chapter carries an operation's
    phrase, the entry has done its job and must go."""
    section = _section()
    assert set(AWAITING_CHAPTER) <= set(PHRASES), "an AWAITING_CHAPTER entry has no phrase"
    landed = sorted(op for op in AWAITING_CHAPTER if PHRASES[op].lower() in section)
    assert not landed, (
        f"chapter 80 now names {landed}; remove them from AWAITING_CHAPTER.")


def test_nothing_here_is_filed_by_a_tool_yet():
    """NOT_YET_FILED expires: once any tool module names one of its
    operations, the operation is something an assistant can do, and it
    belongs in PHRASES and in chapter 80."""
    tools = ROOT / "src" / "mcp_tools"
    texts = {p.name: p.read_text(encoding="utf-8") for p in sorted(tools.glob("*.py"))}
    assert texts, "no tool modules found; the sweep would pass on nothing"
    filed = {(op, name) for op in NOT_YET_FILED for name, text in texts.items()
             if f'"{op}"' in text or f"'{op}'" in text}
    assert not filed, (
        f"these operations are filed by a tool now: {sorted(filed)}. Move them "
        "from NOT_YET_FILED into PHRASES and add their line to chapter 80.")


def test_the_expiry_sweep_can_fire():
    """Control: the tool that files captions names its operation the way the
    sweep looks for, so a Wave 3 tool naming media.add would be caught."""
    text = (ROOT / "src" / "mcp_tools" / "propose_content.py").read_text(encoding="utf-8")
    assert '"media.set_caption"' in text
