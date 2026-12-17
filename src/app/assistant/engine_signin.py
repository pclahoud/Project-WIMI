"""The plan engines' sign-ins: which one a profile uses, and the guided sign-in (#1193 Wave 2).

The plan (*Install, sign-in, and where the token lives*) and the owner's
answers N1, N4, N5 and N6 (#1193 comments 15863, 15868, 15873), and the
newest, 16001 (macOS Claude: "Offer it, say so"):

* **The agent is per profile.** Each profile has its own working folder,
  ``app_data/assistant_engines/profiles/<profile_uuid>/<engine>/``, which is
  ``CLAUDE_CONFIG_DIR`` or ``CODEX_HOME`` for its turns, and a small
  ``signin.json`` beside it recording which sign-in it chose on this
  computer. The folder is device-local and never in a ``.wimi``, so a
  profile copied to another computer chooses again there. No migration.
* **The sign-in is the student's choice, per profile.** *This computer's
  sign-in* (``computer``) or *this profile's own* (``profile``).
  *This computer's sign-in* is, per engine, the first of:

  1. **WIMI's sign-in for this computer** (N4): Claude's token in the key
     store under ``computer:<device_id>:claude_plan``; Codex's own sign-in in
     ``assistant_engines/computer/<device_id>/codex/``.
  2. **The student's own** Claude Code or Codex sign-in, when it can be used
     without the student's other settings (Wave 0 item 11):

     - Claude, on every system: the engine runs in the student's own
       config folder, with ``setting_sources=[]``, ``strict_mcp_config`` and
       ``CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`` (Wave 0 item 11: separable that
       way on Windows and macOS), and the screen says WIMI's conversations
       are then also kept in the student's Claude Code folder (owner,
       comment 16001, for the Mac; "Yes, all systems", comment 16330). On
       macOS there is no file to do anything
       else with: the sign-in is a Keychain item tied to the exact config
       folder string. On Windows and Linux it was a hard or symbolic link to
       ``.credentials.json`` until #1219: Claude Code rewrites that file in
       its own config folder during a turn, which replaced the link with a
       file of its own (measured on Windows machine B, 2026-12-12). The
       profile then held a separate copy of the student's sign-in whose
       refresh could leave the student's own file with a revoked token, and
       the next turn was refused. Running in the student's folder means the
       one file is the student's, refreshed where they keep it. Any
       ``.credentials.json`` left in a profile's Claude folder is removed
       (:func:`_drop_claude_copy`); none belongs there.
     - Codex on macOS and Linux: ``auth.json`` symbolically linked into the
       profile's ``CODEX_HOME`` (Codex's save follows the link). A student
       whose Codex keeps its sign-in in the keyring is *not separable*: only
       that reuse is unavailable, and the screen says why (N5).
     - Codex on Windows: never reused (owner, #1193 comment 16330, "Shared
       computer folder"). Symbolic links need administrator rights there,
       and Codex refuses to save a sign-in file with more than one link
       (openai/codex ``rust-v0.174.0``,
       ``codex-rs/login/src/auth/storage_file.rs:49-53``,
       ``storage_file_windows.rs:129-134``), so a hard-linked
       ``auth.json`` loses every refresh, and with it the student's own
       sign-in. The screen says so (:data:`WINDOWS_CODEX_SENTENCE`).

  On Windows a profile on WIMI's computer sign-in for Codex runs with
  ``CODEX_HOME`` at the computer's one Codex folder instead of a link (owner,
  comment 16330): the one ``auth.json`` keeps a single link, so Codex's
  refresh is saved, and those profiles share Codex's working state there.

* **Where WIMI's own sign-ins are kept.** Claude: the key store
  (``keystore.py``), never a file. Codex: Codex's own ``auth.json`` (the
  file store, passed with ``-c`` on every call because
  ``--ignore-user-config`` drops it, Wave 0 macOS item 4). The plan made the
  keyring store conditional on Wave 0 showing it works on all three systems;
  Linux was not measured, and on Windows ``logout`` leaves its passphrase
  entry behind under a name WIMI cannot derive, so the file store is used
  for every Codex sign-in.

The token is never logged, raised, put on a page or returned by a bridge
slot. The guided sign-in reads it off the engine's terminal, stops at the
first character that cannot be in a token (so at the first line break),
checks its length, hands it straight to the key store and forgets the
screen. Wave 0 found both hazards that rule exists for: the terminal draws
spaces as cursor moves, and it wraps a long line, so a capture that
allowed whitespace took 22 characters of the next line, and a log that
redacted one line at a time showed a token's wrapped tail.

No Qt and no database.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from .engine_install import (
    CLAUDE, CODEX, ENGINE_LABELS, engines_root, scrubbed_environment,
)
from .keystore import computer_owner

logger = logging.getLogger(__name__)

__all__ = [
    "CHOICE_COMPUTER", "CHOICE_PROFILE", "CLAUDE_TOKEN_LENGTH", "EngineLaunch",
    "LEFT_BEHIND_SENTENCE",
    "PLAN_MODELS", "PLAN_REASONING", "PROVIDER_FOR_ENGINE", "PROVIDER_LINKS", "SignInContext", "SignInError",
    "SignInFlow", "build_launch", "choose_computer", "computer_dir",
    "profile_dir", "release_profile", "sign_out_computer", "sign_out_profile",
    "signin_status", "start_sign_in", "stop_using_computer",
]

CHOICE_COMPUTER = "computer"
CHOICE_PROFILE = "profile"

#: The provider kind each engine's sign-in is stored under.
PROVIDER_FOR_ENGINE = {CLAUDE: "claude_plan", CODEX: "chatgpt_plan"}

#: The plan names in a sentence.
PLAN_NAMES = {CLAUDE: "Claude", CODEX: "ChatGPT"}

#: The short list of models per plan (Q5), from what each signed-in plan
#: accepted in Wave 0 item 9. Changed only in a deliberate PR. The engine's
#: default (no model passed) and a typed name are offered beside it.
PLAN_MODELS = {
    CLAUDE: ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"),
    CODEX: ("gpt-6-luna", "gpt-5.6-luna"),
}

#: The Reasoning levels each plan's card offers (#1241), beside *Model's
#: default* (nothing sent). They are what each engine sends something for:
#: ``claude_plan.options_kwargs`` maps ``none`` to ``thinking`` disabled and
#: the rest to ``effort``; Codex takes ``effort`` and has no "off" WIMI has
#: measured, so ``none`` there would send nothing and is not offered. The
#: plan uses the one stored level, ``device_settings.assistant_reasoning_effort``
#: (m045, #1020), as the approved plan says. A test ties these to each
#: engine's own map.
PLAN_REASONING = {
    CLAUDE: ("none", "low", "medium", "high"),
    CODEX: ("low", "medium", "high"),
}

#: ``claude setup-token``'s token, measured on Windows and macOS (Wave 0
#: item 3): 108 characters, valid for one year.
CLAUDE_TOKEN_LENGTH = 108
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9_-]")

#: How long a guided sign-in may take before WIMI ends it.
SIGN_IN_LIMIT_S = 300.0

#: How long a Codex sign-in waits for ``codex login`` to end on its own once
#: the new ``auth.json`` is there, before WIMI calls it done and ends the
#: program (#1265: on Windows the end of the program is not always seen).
CODEX_SETTLE_S = 3.0

#: A wide terminal, so the engine never wraps the link or the token.
TERMINAL_COLUMNS = 500
TERMINAL_ROWS = 50

#: The providers' own pages for the plan and its terms (Q10: "a link to the
#: providers' pages"; nothing else is said about their rules). Opened in the
#: student's browser. Checked by hand in Wave 2's Exit.
PROVIDER_LINKS = {
    CLAUDE: {"plans": "https://claude.com/pricing",
             "terms": "https://www.anthropic.com/legal/consumer-terms",
             "revoke": "https://claude.ai/settings/claude-code"},
    CODEX: {"plans": "https://chatgpt.com/pricing",
            "terms": "https://openai.com/policies/terms-of-use/"},
}

# -- what the choice screen says (comment 15863 Analysis, N5, 16001) ----------

SHARED_COMPUTER_SENTENCE = (
    "Using this computer's sign-in means every profile on this computer that "
    "chooses it uses that one person's plan. That is simplest on your own "
    "laptop; on a shared computer it spends one person's plan for everyone.")
SEPARATE_SENTENCE = (
    "Signing this profile in separately keeps plans apart on a shared "
    "computer, at the cost of one more sign-in.")
SETTINGS_KEPT_OUT_SENTENCE = {
    CLAUDE: ("Either way, WIMI keeps your other Claude Code settings out: your "
             "instruction files, memories, plugins and MCP servers are not used, "
             "because they would change how WIMI's assistant behaves."),
    # #1231 (owner): Codex also reads skills from ~/.agents/skills in the
    # student's own home, which WIMI does not keep out; the sentence says so.
    CODEX: ("Either way, WIMI keeps your other Codex settings out: the "
            "instruction files, memories, skills, settings and MCP servers in "
            "your Codex folder are not used, because they would change how "
            "WIMI's assistant behaves. Skills in the .agents/skills folder in "
            "your home folder are still used."),
}
#: Windows, Codex: reusing the student's own sign-in is not offered (owner,
#: #1193 comment 16330).
WINDOWS_CODEX_SENTENCE = (
    "On Windows, WIMI does not use your own Codex sign-in: Codex cannot save a "
    "refreshed sign-in through the link WIMI would need, which would sign your "
    "own Codex out. Sign this computer in through WIMI, or sign this profile in "
    "separately.")
NOT_SEPARABLE_SENTENCE = {
    CODEX: ("Your own Codex keeps its sign-in in this computer's keyring, which "
            "cannot be used without also bringing in your own Codex settings, so "
            "WIMI does not reuse it. Sign this computer in through WIMI, or sign "
            "this profile in separately."),
}
#: Claude, reusing the student's own sign-in (owner, comment 16001, for the
#: Mac; every system since #1219).
OWN_FOLDER_SENTENCE = (
    "Using your own Claude Code sign-in means WIMI runs Claude in your Claude "
    "Code folder, so WIMI's conversations will also be kept in your Claude Code "
    "folder.")
#: Said after *Sign this computer out* when some of Codex's working files in
#: the computer's folder could not be removed (#1232): the sign-in itself is
#: gone either way; what is left goes before the next sign-in there.
LEFT_BEHIND_SENTENCE = (
    "This computer is signed out. A few of ChatGPT's working files in WIMI's "
    "folder were still in use and could not be removed yet; WIMI removes them "
    "before this computer next signs in to ChatGPT through WIMI.")

SIGN_OUT_COMPUTER_WARNING = {
    CLAUDE: ("Every profile on this computer that uses this sign-in will be signed "
             "out, and each will have to choose again. Signing out here does not "
             "cancel the sign-in itself: to do that, revoke it in your Claude "
             "account's Claude Code settings (the link below)."),
    CODEX: ("Every profile on this computer that uses this sign-in will be signed "
            "out, and each will have to choose again."),
}
#: A device code needs a ChatGPT setting first (Wave 0 item 4).
DEVICE_CODE_SENTENCE = (
    "If ChatGPT refuses the code, turn on device code sign-in for Codex in "
    "ChatGPT's security settings, then try again.")


class SignInError(Exception):
    """A sentence for the student; never carries a token."""


# -- where things are ------------------------------------------------------------

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def _segment(value: str, what: str) -> str:
    value = str(value or "")
    if not _SAFE_SEGMENT.match(value):
        raise SignInError(f"WIMI cannot name a folder for this {what}.")
    return value


def profile_root(app_data_dir, profile_uuid: str) -> Path:
    return engines_root(app_data_dir) / "profiles" / _segment(profile_uuid, "profile")


def profile_dir(app_data_dir, profile_uuid: str, engine: str) -> Path:
    """The profile's working folder for ``engine``: ``CLAUDE_CONFIG_DIR`` or
    ``CODEX_HOME`` for its turns."""
    return profile_root(app_data_dir, profile_uuid) / engine


def work_dir(app_data_dir, profile_uuid: str, engine: str) -> Path:
    """An empty folder the engine runs in (``cwd`` / ``-C``)."""
    return profile_root(app_data_dir, profile_uuid) / f"{engine}-work"


def computer_dir(app_data_dir, device_id: str, engine: str) -> Path:
    """WIMI's sign-in for this computer: Codex's home holding only the
    sign-in, or the folder Claude's ``setup-token`` runs in (its token goes to
    the key store)."""
    return engines_root(app_data_dir) / "computer" / _segment(device_id, "computer") / engine


@dataclass
class SignInContext:
    """Everything the sign-in rules read. ``system`` is ``windows``,
    ``darwin`` or ``linux``; ``home`` and ``env`` are the student's, for
    finding their own Claude Code and Codex; ``keychain_has`` answers whether
    a macOS Keychain item of that service name exists, without reading it."""
    app_data_dir: Path
    profile_uuid: str
    device_id: str
    keystore: Any
    system: str = field(default_factory=lambda: _this_system())
    home: Path = field(default_factory=Path.home)
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    keychain_has: Optional[Callable[[str], bool]] = None
    runner: Optional[Callable[..., int]] = None


def _this_system() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


# -- the profile's choice ------------------------------------------------------------


def _choices_path(ctx: SignInContext) -> Path:
    return profile_root(ctx.app_data_dir, ctx.profile_uuid) / "signin.json"


#: Which of this computer's sign-ins a ``computer`` choice was made on
#: (#1252): WIMI's own (``wimi``) or the student's own (``student``). Kept
#: beside the choice in ``signin.json`` under ``sources``, so a file an
#: earlier build reads still holds the same ``{engine: choice}`` strings.
SOURCE_WIMI = "wimi"
SOURCE_STUDENT = "student"


def _read_choices(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _recorded_source(data: Dict[str, Any], engine: str) -> Optional[str]:
    sources = data.get("sources")
    value = sources.get(engine) if isinstance(sources, dict) else None
    return value if value in (SOURCE_WIMI, SOURCE_STUDENT) else None


def read_choice(ctx: SignInContext, engine: str) -> Optional[str]:
    value = _read_choices(_choices_path(ctx)).get(engine)
    return value if value in (CHOICE_COMPUTER, CHOICE_PROFILE) else None


def read_computer_source(ctx: SignInContext, engine: str) -> Optional[str]:
    """Which computer sign-in this profile's ``computer`` choice was made on,
    or ``None`` for a choice an earlier build recorded without one."""
    return _recorded_source(_read_choices(_choices_path(ctx)), engine)


def _write_choices(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temporary, path)


def _write_choice(ctx: SignInContext, engine: str, choice: Optional[str],
                  source: Optional[str] = None) -> None:
    """Record ``choice``; a ``computer`` choice also records ``source``, the
    computer sign-in it was made on. Any other choice drops the source."""
    path = _choices_path(ctx)
    data = _read_choices(path)
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    if choice is None:
        data.pop(engine, None)
    else:
        data[engine] = choice
    if choice == CHOICE_COMPUTER and source in (SOURCE_WIMI, SOURCE_STUDENT):
        sources[engine] = source
    else:
        sources.pop(engine, None)
    if sources:
        data["sources"] = sources
    else:
        data.pop("sources", None)
    _write_choices(path, data)


# -- the student's own sign-in ----------------------------------------------------------


def _student_claude_dir(ctx: SignInContext) -> Optional[str]:
    """The config folder the student's own Claude Code uses, exactly as they
    named it (the Keychain item is tied to that string), or ``None`` for the
    default."""
    value = ctx.env.get("CLAUDE_CONFIG_DIR")
    return value if value else None


def _keychain_service(config_dir: Optional[str]) -> str:
    """Claude Code's Keychain item name (Wave 0, macOS item 11)."""
    if config_dir is None:
        return "Claude Code-credentials"
    digest = hashlib.sha256(config_dir.encode("utf-8")).hexdigest()[:8]
    return f"Claude Code-credentials-{digest}"


def _student_codex_home(ctx: SignInContext) -> Path:
    value = ctx.env.get("CODEX_HOME")
    return Path(value) if value else Path(ctx.home) / ".codex"


_KEYRING_STORE = re.compile(
    r"^\s*cli_auth_credentials_store\s*=\s*[\"'](keyring|auto)[\"']", re.MULTILINE)


@dataclass
class StudentSignIn:
    """The student's own sign-in for one engine, as found (never read)."""
    present: bool
    separable: bool
    #: ``link`` (Codex: ``auth.json`` linked into WIMI's folder) or
    #: ``own_folder`` (Claude: run in the student's own folder, #1219).
    method: Optional[str] = None
    source: Optional[Path] = None
    config_dir: Optional[str] = None
    why_not: Optional[str] = None


def find_student_sign_in(ctx: SignInContext, engine: str) -> StudentSignIn:
    if engine == CLAUDE:
        named = _student_claude_dir(ctx)
        if ctx.system == "darwin":
            has = ctx.keychain_has or _keychain_has
            if has(_keychain_service(named)):
                return StudentSignIn(True, True, "own_folder", config_dir=named)
            return StudentSignIn(False, False)
        folder = Path(named) if named else Path(ctx.home) / ".claude"
        source = folder / ".credentials.json"
        if source.is_file():
            # Run in the student's own folder, never a link to the file
            # (#1219: Claude Code rewrites it during a turn).
            return StudentSignIn(True, True, "own_folder", source=source, config_dir=named)
        return StudentSignIn(False, False)
    home = _student_codex_home(ctx)
    source = home / "auth.json"
    if ctx.system == "windows":
        # Never reused on Windows (owner, #1193 comment 16330).
        try:
            config = (home / "config.toml").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            config = ""
        if source.is_file() or _KEYRING_STORE.search(config):
            return StudentSignIn(True, False, why_not=WINDOWS_CODEX_SENTENCE)
        return StudentSignIn(False, False)
    if source.is_file():
        return StudentSignIn(True, True, "link", source=source)
    try:
        config = (home / "config.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        config = ""
    if _KEYRING_STORE.search(config):
        return StudentSignIn(True, False, why_not=NOT_SEPARABLE_SENTENCE[CODEX])
    return StudentSignIn(False, False)


def _keychain_has(service: str) -> bool:
    """Whether a generic Keychain item named ``service`` exists. Asks for
    its attributes only, never its secret (no ``-w``), with every output
    discarded."""
    try:
        completed = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


# -- WIMI's own sign-ins -------------------------------------------------------------------


def _wimi_computer_present(ctx: SignInContext, engine: str) -> bool:
    if engine == CLAUDE:
        return _store_has(ctx, computer_owner(ctx.device_id))
    return (computer_dir(ctx.app_data_dir, ctx.device_id, CODEX) / "auth.json").is_file()


def _store_has(ctx: SignInContext, owner: str) -> bool:
    try:
        return bool(ctx.keystore.available() and ctx.keystore.has(owner, "claude_plan"))
    except Exception:  # noqa: BLE001 - a broken store reads as none
        return False


def _own_codex_file(path: Path) -> bool:
    """A Codex sign-in this profile owns: a real file, not a link to the
    computer's or the student's."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return not os.path.islink(path) and info.st_nlink == 1 and path.is_file()


def _profile_present(ctx: SignInContext, engine: str) -> bool:
    if engine == CLAUDE:
        return _store_has(ctx, ctx.profile_uuid)
    # A profile on this computer's sign-in never owns an ``auth.json``: a
    # lone one there is a link the computer's sign-out or a rewrite left
    # behind, not a sign-in of the profile's own (#1220).
    if read_choice(ctx, CODEX) == CHOICE_COMPUTER:
        return False
    return _own_codex_file(profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX) / "auth.json")


# -- status ----------------------------------------------------------------------------------


def signin_status(ctx: SignInContext, engine: str) -> Dict[str, Any]:
    """What Settings draws for ``engine`` in this profile, and the panel's
    problem code (``None``, ``not_signed_in`` or ``computer_signed_out``).
    Holds no token and no credential's content."""
    plan = PLAN_NAMES[engine]
    choice = read_choice(ctx, engine)
    wimi = _wimi_computer_present(ctx, engine)
    student = find_student_sign_in(ctx, engine)
    profile_own = _profile_present(ctx, engine)
    student_usable = student.present and student.separable
    computer_usable = wimi or student_usable
    # What *Use the sign-in already on this computer* would choose now.
    offered = SOURCE_WIMI if wimi else (SOURCE_STUDENT if student_usable else None)

    if choice == CHOICE_PROFILE:
        source = "profile" if profile_own else None
        problem = None if profile_own else "not_signed_in"
    elif choice == CHOICE_COMPUTER:
        # The choice holds only for the sign-in it was made on (#1252, owner
        # #1193 comment 16646): after *Sign this computer out* a profile on
        # WIMI's sign-in chooses again, never falling through to the
        # student's own. A choice recorded before #1252 has no source and is
        # read as it always was (WIMI's first); the computer's sign-out
        # records ``wimi`` on each such profile before it signs out.
        recorded = read_computer_source(ctx, engine)
        if recorded == SOURCE_WIMI:
            source = SOURCE_WIMI if wimi else None
        elif recorded == SOURCE_STUDENT:
            source = SOURCE_STUDENT if student_usable else None
        else:
            source = offered
        problem = None if source else "computer_signed_out"
    else:
        source, problem = None, "not_signed_in"

    if source == "profile":
        line = f"Signed in with {plan} for this profile."
    elif source == "wimi":
        line = (f"Signed in with {plan}, using this computer's sign-in "
                f"(signed in for this computer through WIMI).")
    elif source == "student":
        line = (f"Signed in with {plan}, using this computer's sign-in "
                f"(your own {ENGINE_LABELS[engine]}'s).")
    elif problem == "computer_signed_out":
        line = (f"This profile used this computer's {plan} sign-in, and it has been "
                f"signed out. Choose how this profile signs in again.")
    else:
        line = f"Not signed in with {plan} yet. Choose how this profile signs in."

    offers: List[str] = []
    if computer_usable:
        offers.append("use_computer")
    else:
        offers.append("sign_in_computer")
    offers.append("sign_in_profile")

    notes: List[str] = [SHARED_COMPUTER_SENTENCE, SEPARATE_SENTENCE,
                        SETTINGS_KEPT_OUT_SENTENCE[engine]]
    if student.present and not student.separable and student.why_not:
        notes.append(student.why_not)
    uses_own_folder = student.method == "own_folder" and (
        source == SOURCE_STUDENT or (source is None and offered == SOURCE_STUDENT))
    if uses_own_folder:
        notes.append(OWN_FOLDER_SENTENCE)

    return {
        "engine": engine,
        "choice": choice,
        "source": source,
        "problem": problem,
        "status": line,
        "offers": offers,
        "notes": notes,
        "computer": {"wimi": wimi, "student": student.present,
                     "student_separable": student.present and student.separable,
                     "own_folder": uses_own_folder},
        "profile_signed_in": profile_own,
        # Shown only for WIMI's own computer sign-in, never the student's (N6:
        # any profile may press it, after the warning).
        "can_sign_out_computer": wimi,
        "sign_out_computer_warning": SIGN_OUT_COMPUTER_WARNING[engine],
        "can_stop_using_computer": choice == CHOICE_COMPUTER,
        "can_sign_out_profile": profile_own,
        "links": dict(PROVIDER_LINKS[engine]),
    }


# -- changing the choice ------------------------------------------------------------------------


def choose_computer(ctx: SignInContext, engine: str) -> None:
    """*Use the sign-in already on this computer*."""
    status = signin_status(ctx, engine)
    if "use_computer" not in status["offers"]:
        raise SignInError(
            f"There is no {PLAN_NAMES[engine]} sign-in on this computer to use yet. "
            f"Choose \"Sign this computer in through WIMI\".")
    if status["profile_signed_in"]:
        raise SignInError(
            "This profile is signed in separately. Press Sign out first, then "
            "choose this computer's sign-in.")
    if engine == CLAUDE:
        _drop_claude_copy(ctx)
    elif ctx.system == "windows":
        # No ``auth.json`` in a Windows profile on the computer's sign-in.
        _drop_computer_name(ctx.app_data_dir, ctx.profile_uuid, CODEX)
    # WIMI's own first, as before; the one it is made on is recorded (#1252).
    _write_choice(ctx, engine, CHOICE_COMPUTER,
                  SOURCE_WIMI if status["computer"]["wimi"] else SOURCE_STUDENT)


def stop_using_computer(ctx: SignInContext, engine: str) -> None:
    """*Stop using this computer's sign-in*: this profile's choice and its own
    links, and nothing else. The computer's sign-in, the student's own files
    and every other profile are untouched. A name left in the profile's
    folder by the computer's sign-in goes whatever it has become (#1220)."""
    if read_choice(ctx, engine) == CHOICE_COMPUTER:
        _drop_computer_name(ctx.app_data_dir, ctx.profile_uuid, engine)
        _write_choice(ctx, engine, None)
    else:
        _drop_links(ctx, engine)
    if engine == CLAUDE:
        _drop_claude_copy(ctx)


def _drop_links(ctx: SignInContext, engine: str) -> None:
    """Remove this profile's NAME for a linked credential, never the file it
    names. A file of the profile's own is left alone."""
    folder = profile_dir(ctx.app_data_dir, ctx.profile_uuid, engine)
    name = folder / (".credentials.json" if engine == CLAUDE else "auth.json")
    try:
        info = os.lstat(name)
    except OSError:
        return
    if os.path.islink(name) or info.st_nlink > 1:
        name.unlink()


def _credential_name(app_data_dir, profile_uuid: str, engine: str) -> Path:
    return profile_dir(app_data_dir, profile_uuid, engine) / (
        ".credentials.json" if engine == CLAUDE else "auth.json")


def _remove_name(name: Path) -> bool:
    """Remove ``name`` from its folder whatever it is: a link's name (never
    the file it names) or a file. ``True`` if there was one."""
    try:
        os.lstat(name)
    except OSError:
        return False
    try:
        name.unlink()
    except FileNotFoundError:
        return False
    return True


def _drop_computer_name(app_data_dir, profile_uuid: str, engine: str) -> None:
    """For a profile on this computer's sign-in: the credential name in its
    folder, whether it is still a link or has been split from the file it
    named. Such a profile owns no sign-in file, so nothing of its own goes."""
    _remove_name(_credential_name(app_data_dir, profile_uuid, engine))


def _drop_claude_copy(ctx: SignInContext) -> None:
    """No Claude sign-in is ever kept as a file in a profile's folder: a
    profile's own and WIMI's computer sign-in are in the key store, and the
    student's own is used where it is (#1219). A ``.credentials.json`` there
    is a link from before #1219, or the copy Claude Code wrote over it."""
    _remove_name(_credential_name(ctx.app_data_dir, ctx.profile_uuid, CLAUDE))


def _profiles_using_computer(ctx: SignInContext, engine: str) -> List[str]:
    """Every profile on this computer whose recorded choice for ``engine``
    is WIMI's own sign-in for this computer, read from each profile's
    ``signin.json``: a ``computer`` choice made on it, or one recorded
    before #1252 with no source (while WIMI's sign-in is there, it is the
    one such a profile uses). A choice made on the student's own sign-in is
    not one of them (#1252)."""
    root = engines_root(ctx.app_data_dir) / "profiles"
    found: List[str] = []
    try:
        folders = sorted(root.iterdir())
    except OSError:
        return found
    for folder in folders:
        if not folder.is_dir() or not _SAFE_SEGMENT.match(folder.name):
            continue
        data = _read_choices(folder / "signin.json")
        if data.get(engine) == CHOICE_COMPUTER \
                and _recorded_source(data, engine) != SOURCE_STUDENT:
            found.append(folder.name)
    return found


def _pin_to_wimi(ctx: SignInContext, users: List[str], engine: str) -> None:
    """Record that each of ``users`` chose WIMI's computer sign-in, so after
    it is signed out each must choose again (#1252, owner #1193 comment
    16646) rather than falling through to the student's own."""
    root = engines_root(ctx.app_data_dir) / "profiles"
    for uuid in users:
        path = root / uuid / "signin.json"
        data = _read_choices(path)
        if data.get(engine) != CHOICE_COMPUTER:
            continue
        sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
        if sources.get(engine) == SOURCE_WIMI:
            continue
        sources[engine] = SOURCE_WIMI
        data["sources"] = sources
        try:
            _write_choices(path, data)
        except OSError as exc:
            logger.warning("%s: a profile's choice was not recorded: %s",
                           engine, type(exc).__name__)


def sign_out_profile(ctx: SignInContext, engine: str) -> bool:
    """*Sign out* for a profile signed in separately: its key-store entry or
    its own Codex sign-in, and nothing else. ``True`` if there was one."""
    removed = False
    if engine == CLAUDE:
        _drop_claude_copy(ctx)
        if _store_has(ctx, ctx.profile_uuid):
            ctx.keystore.delete(ctx.profile_uuid, "claude_plan")
            removed = True
    else:
        home = profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX)
        auth = home / "auth.json"
        # A running app-server keeps using the sign-in it read (#1232).
        _stop_codex_engines(home)
        if _own_codex_file(auth):
            _codex_logout(ctx, home)
            _unlink(auth)
            removed = True
        # ``codex login``'s log goes with the sign-in it recorded (see
        # :func:`_clear_computer_home`); the profile's conversations stay.
        _unlink(home / "log" / "codex-login.log")
    if read_choice(ctx, engine) == CHOICE_PROFILE:
        _write_choice(ctx, engine, None)
    return removed


def sign_out_computer(ctx: SignInContext, engine: str, *, confirmed: bool,
                      left_behind: Optional[List[str]] = None) -> bool:
    """*Sign this computer out*: WIMI's own sign-in for this computer, and
    every profile's link to it. Never the student's own sign-in. Refused
    unless the student has confirmed :data:`SIGN_OUT_COMPUTER_WARNING`. Each
    profile that used it gets ``computer_signed_out`` from its own status,
    and no profile folder is left holding the sign-in (#1220: a hard link
    outlives the name it was made from, so removing only the computer's
    file left a working copy in every profile that used it).

    Codex: every app-server this WIMI has running on the computer's folder,
    or on the folder of a profile that used it, is stopped first (#1232: on
    Windows a running one holds its SQLite files open, and they could not be
    deleted). Whatever still cannot be removed is named, relative to the
    folder, in ``left_behind`` when a list is given, and is removed before
    the computer's next sign-in (:func:`start_sign_in`)."""
    if not confirmed:
        raise SignInError(SIGN_OUT_COMPUTER_WARNING[engine])
    users = _profiles_using_computer(ctx, engine)
    if engine == CLAUDE:
        # Claude's computer sign-in is in the key store and never reaches a
        # profile's folder; a file there is a leftover all the same.
        for uuid in users:
            _drop_computer_name(ctx.app_data_dir, uuid, CLAUDE)
        owner = computer_owner(ctx.device_id)
        if not _store_has(ctx, owner):
            return False
        _pin_to_wimi(ctx, users, CLAUDE)
        ctx.keystore.delete(owner, "claude_plan")
        return True
    home = computer_dir(ctx.app_data_dir, ctx.device_id, CODEX)
    auth = home / "auth.json"
    _stop_codex_engines(home)
    for uuid in users:
        _stop_codex_engines(profile_dir(ctx.app_data_dir, uuid, CODEX))
    present = auth.is_file()
    # Any profile still holding the same file is signed out with it, whatever
    # its recorded choice says now.
    names = [_credential_name(ctx.app_data_dir, uuid, CODEX) for uuid in users]
    if present:
        names += [name for name in _linked_profile_names(ctx, auth) if name not in names]
    if present:
        _pin_to_wimi(ctx, users, CODEX)
        # Logout revokes on the server too (Wave 0 item 12).
        _codex_logout(ctx, home)
        _unlink(auth)
    for name in names:
        _remove_name(name)
    left = _clear_computer_home(home)
    if left_behind is not None:
        left_behind.extend(left)
    return present


def _stop_codex_engines(home: Path) -> int:
    """Stop every Codex app-server this WIMI has running with ``CODEX_HOME``
    at ``home`` (#1232). Best effort: what they still hold is reported by the
    removal that follows."""
    from .engines.chatgpt_plan import stop_codex_sessions  # noqa: PLC0415
    try:
        return stop_codex_sessions(str(home))
    except Exception as exc:  # noqa: BLE001
        logger.warning("codex engines not stopped: %s", type(exc).__name__)
        return 0


#: How often, and how far apart, emptying the computer's Codex folder is
#: tried before what is left is reported (#1232). A program that has just
#: exited can take a moment to let go of a file on Windows.
CLEAR_ATTEMPTS = 5
CLEAR_PAUSE_S = 0.2


def _clear_computer_home(home: Path, *, attempts: int = CLEAR_ATTEMPTS,
                         pause: float = CLEAR_PAUSE_S) -> List[str]:
    """The computer's Codex home holds the sign-in, and on Windows the
    working state the profiles on it share (owner, #1193 comment 16330);
    signing it out empties it: that state, ``auth.lock``, and
    ``log/codex-login.log``, which ``codex login`` appends to
    (openai/codex ``rust-v0.174.0``, ``codex-rs/cli/src/login.rs:61-120``).
    At Codex's default filter that log carries no token, code or verifier,
    only that a callback arrived and the sanitised endpoints
    (``login/src/server.rs:385``, ``login/src/oauth/diagnostics.rs:4-17``);
    a failed revoke's error text is written at warn and was not traced, and
    a debug level would add a raw error body. So it goes with the sign-in.

    Never silently (#1232): it is tried :data:`CLEAR_ATTEMPTS` times, and
    what is still there is returned, relative to ``home`` (names only, never
    read), and logged as a count."""
    if home.is_symlink():
        _unlink(home)  # a link's name, never what it names
        return []
    if not home.is_dir():
        return []
    for attempt in range(max(1, attempts)):
        try:
            shutil.rmtree(home)
        except FileNotFoundError:
            pass
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(pause)
                continue
        if not home.exists():
            return []
    left = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if not p.is_dir())
    logger.warning("codex: %d file(s) left in the computer's folder after sign-out", len(left))
    return left


def _linked_profile_names(ctx: SignInContext, source: Path) -> List[Path]:
    """Every profile's ``auth.json`` that is the same file as ``source`` (a
    hard link) or a symbolic link naming it."""
    root = engines_root(ctx.app_data_dir) / "profiles"
    found: List[Path] = []
    try:
        folders = sorted(root.iterdir())
    except OSError:
        return found
    for folder in folders:
        name = folder / CODEX / "auth.json"
        try:
            os.lstat(name)
        except OSError:
            continue
        try:
            same = (os.path.islink(name) and os.readlink(name) == str(source)) \
                or os.path.samefile(name, source)
        except OSError:
            same = False
        if same:
            found.append(name)
    return found


def release_profile(app_data_dir, profile_uuid: str, keystore) -> None:
    """Deleting a profile for good: its own Claude sign-in and its working
    folders. Never either computer sign-in, the student's own folders or the
    shared program. ``rmtree`` removes a link's name and never follows it."""
    try:
        if keystore.available() and keystore.has(profile_uuid, "claude_plan"):
            keystore.delete(profile_uuid, "claude_plan")
    except Exception as exc:  # noqa: BLE001 - the folder still goes
        logger.warning("profile sign-in not removed: %s", type(exc).__name__)
    root = profile_root(app_data_dir, profile_uuid)
    if root.exists():
        shutil.rmtree(root)


# -- building the engine ------------------------------------------------------------------------


@dataclass
class EngineLaunch:
    """What Wave 3 and 4 start the engine with. ``env`` may hold the token,
    so this object is never logged, serialised or returned by a slot; its
    ``repr`` names no value of ``env``."""
    engine: str
    program: str
    env: Dict[str, str]
    config_dir: Optional[str]
    cwd: str
    model: Optional[str]
    source: str
    #: Claude: ``ClaudeAgentOptions`` fields. Codex: ``args`` before the
    #: subcommand's own.
    options: Dict[str, Any]

    def __repr__(self) -> str:  # never the environment's values
        return (f"EngineLaunch(engine={self.engine!r}, source={self.source!r}, "
                f"env_keys={sorted(self.env)!r})")

    __str__ = __repr__


def build_launch(ctx: SignInContext, engine: str, program: str, *,
                 model: Optional[str] = None) -> EngineLaunch:
    """The engine's program, environment and options for this profile's
    sign-in. Raises :class:`SignInError` with the panel's sentence when the
    profile is not signed in."""
    status = signin_status(ctx, engine)
    if status["problem"]:
        raise SignInError(status["status"])
    source = status["source"]
    folder = profile_dir(ctx.app_data_dir, ctx.profile_uuid, engine)
    folder.mkdir(parents=True, exist_ok=True)
    cwd = work_dir(ctx.app_data_dir, ctx.profile_uuid, engine)
    cwd.mkdir(parents=True, exist_ok=True)
    env = scrubbed_environment(ctx.env)
    model = model or None  # "the engine's default": nothing is passed

    if engine == CLAUDE:
        config_dir: Optional[str] = str(folder)
        # No sign-in of any kind is ever kept in the profile's Claude folder:
        # a link left by a build before #1219, or the copy Claude Code wrote
        # over it, goes before every turn.
        _drop_claude_copy(ctx)
        if source in ("profile", "wimi"):
            owner = ctx.profile_uuid if source == "profile" else computer_owner(ctx.device_id)
            token = ctx.keystore.get(owner, "claude_plan")
            if not token:
                raise SignInError(status["status"])
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        else:
            # The student's own sign-in: the engine runs in their folder, so
            # a refresh is written to their own file (#1219).
            config_dir = find_student_sign_in(ctx, CLAUDE).config_dir  # None: the default
        if config_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = config_dir
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        options: Dict[str, Any] = {
            "cli_path": program, "cwd": str(cwd), "tools": [], "setting_sources": [],
            "strict_mcp_config": True,
        }
        if model:
            options["model"] = model
        return EngineLaunch(CLAUDE, program, env, config_dir, str(cwd), model, source, options)

    auth = folder / "auth.json"
    home = folder
    if source == "wimi" and ctx.system == "windows":
        # Windows: the computer's one Codex folder, no link (owner, #1193
        # comment 16330). The profile's own folder holds no ``auth.json``:
        # a hard link left by an earlier build would give the computer's
        # file a second link, and Codex would refuse to save its refresh.
        _drop_computer_name(ctx.app_data_dir, ctx.profile_uuid, CODEX)
        home = computer_dir(ctx.app_data_dir, ctx.device_id, CODEX)
    elif source == "wimi":
        _ensure_link(ctx, computer_dir(ctx.app_data_dir, ctx.device_id, CODEX) / "auth.json", auth)
    elif source == "student":
        _ensure_link(ctx, find_student_sign_in(ctx, CODEX).source, auth)
    env["CODEX_HOME"] = str(home)
    args = ["--ignore-user-config", "--ignore-rules",
            "-c", 'cli_auth_credentials_store="file"']
    if model:
        args += ["-m", model]
    return EngineLaunch(CODEX, program, env, str(home), str(cwd), model, source,
                        {"args": args})


def _ensure_link(ctx: SignInContext, source: Optional[Path], name: Path) -> None:
    """Point ``name`` at ``source``: a hard link on Windows (symbolic links
    need administrator rights there), a symbolic link elsewhere (it reports
    a sign-out truthfully, Wave 0 macOS item 12). Re-made before each turn
    when it no longer names the source: the plan's fallback for a refresh
    that rewrites the file by rename."""
    if source is None or not Path(source).is_file():
        raise SignInError("This computer's sign-in could not be found. Choose how "
                          "this profile signs in again.")
    source = Path(source)
    if _link_is_current(ctx, source, name):
        return
    # Only a profile on this computer's sign-in is linked, and such a profile
    # owns no sign-in file (``choose_computer`` refuses while it has one), so
    # whatever is at ``name`` is a link that has been split from the file it
    # named. It is replaced, never read as a sign-in of the profile's own:
    # that read is what told a profile on the computer's sign-in it was
    # "signed in separately" (#1219, #1220).
    _remove_name(name)
    name.parent.mkdir(parents=True, exist_ok=True)
    try:
        if ctx.system == "windows":
            os.link(source, name)
        else:
            os.symlink(source, name)
    except OSError as exc:
        logger.info("credential link not made: %s", type(exc).__name__)
        raise SignInError(
            "WIMI could not use this computer's sign-in from its own folder (it "
            "must be on the same drive as WIMI's data). Sign this profile in "
            "separately instead.") from None


def _link_is_current(ctx: SignInContext, source: Path, name: Path) -> bool:
    try:
        if ctx.system == "windows":
            return os.path.samefile(source, name) and not os.path.islink(name)
        return os.path.islink(name) and os.readlink(name) == str(source)
    except OSError:
        return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _codex_logout(ctx: SignInContext, home: Path) -> None:
    """``codex logout`` in ``home``, which revokes on the server. Best effort:
    the file goes whether or not the program could be reached."""
    runner = ctx.runner
    if runner is None:
        return
    env = scrubbed_environment(ctx.env)
    env["CODEX_HOME"] = str(home)
    try:
        runner(["logout", "-c", 'cli_auth_credentials_store="file"'], env=env)
    except Exception as exc:  # noqa: BLE001
        logger.info("codex logout did not run: %s", type(exc).__name__)


# -- the guided sign-in ----------------------------------------------------------------------------

_CSI = re.compile(r"\x1b\[([0-9;?]*)([@-~])")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_OTHER_ESC = re.compile(r"\x1b[@-Z\\-_]")
_URL = re.compile(r"https://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")
_USER_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")


def screen_text(raw: str) -> str:
    """The engine's terminal output as text: a cursor move right is a space,
    a move to another row or column is a line break, colour is dropped."""
    def csi(match):
        final = match.group(2)
        if final == "C":
            return " "
        if final in "ABEFGHfd":
            return "\n"
        return ""
    text = _OSC.sub("", raw)
    text = _CSI.sub(csi, text)
    text = _OTHER_ESC.sub("", text)
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _Parser:
    """Reads the engine's screen as it arrives. Keeps a short tail of text
    for finding the link; keeps nothing once the token is found."""

    def __init__(self, engine: str):
        self.engine = engine
        self.tail = ""
        self.link: Optional[str] = None
        self.user_code: Optional[str] = None
        self.code_box = False
        self.token: Optional[str] = None
        self.token_bad = False
        self._after_marker = False
        self._done = False

    def feed(self, raw: str) -> None:
        if self._done:
            return
        self.tail = (self.tail + screen_text(raw))[-8192:]
        compact = re.sub(r"\s+", "", self.tail).lower()
        if self.link is None:
            match = _URL.search(self.tail)
            # A link counts only once a character after it shows it ended.
            if match and match.end() < len(self.tail):
                self.link = match.group(0)
        if self.engine == CODEX:
            if self.user_code is None:
                match = _USER_CODE.search(self.tail)
                if match:
                    self.user_code = match.group(0)
            return
        if "pastecode" in compact:
            self.code_box = True
        if not self._after_marker and "youroauthtoken" in compact:
            self._after_marker = True
        if self._after_marker:
            self._take_token()

    def _take_token(self) -> None:
        start = self.tail.find("sk-ant-")
        if start < 0:
            return
        end = start
        while end < len(self.tail) and _TOKEN_CHARS.match(self.tail[end]):
            end += 1
        if end >= len(self.tail):
            return  # not ended yet: wait for the line break
        candidate = self.tail[start:end]
        if len(candidate) == CLAUDE_TOKEN_LENGTH:
            self.token = candidate
        else:
            self.token_bad = True
        self.forget()

    def forget(self) -> None:
        """Drop everything read from the screen, and read no more."""
        self.tail = ""
        self._done = True


class _Terminal:
    """The engine in a pseudo-terminal: ``pty`` on POSIX, ConPTY through
    ``pywinpty`` on Windows (``setup-token`` prints nothing without one,
    Wave 0 item 3)."""

    def __init__(self, argv: List[str], env: Mapping[str, str], cwd: str):
        self._windows = sys.platform.startswith("win")
        if self._windows:
            from winpty import PtyProcess  # noqa: PLC0415 - Windows only
            self._proc = PtyProcess.spawn(argv, cwd=cwd, env=dict(env),
                                          dimensions=(TERMINAL_ROWS, TERMINAL_COLUMNS))
            self._fd = None
            return
        import fcntl  # noqa: PLC0415 - POSIX only
        import struct  # noqa: PLC0415
        import termios  # noqa: PLC0415
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ,
                    struct.pack("HHHH", TERMINAL_ROWS, TERMINAL_COLUMNS, 0, 0))
        try:
            self._proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                          env=dict(env), cwd=cwd, start_new_session=True,
                                          close_fds=True)
        finally:
            os.close(slave)
        self._fd = master

    def read(self, timeout: float = 0.2) -> Optional[str]:
        """Text, ``""`` for nothing yet, ``None`` at the end."""
        if self._windows:
            if not self._proc.isalive():
                return None
            try:
                return self._proc.read(4096)
            except EOFError:
                return None
        import select  # noqa: PLC0415
        ready, _, _ = select.select([self._fd], [], [], timeout)
        if not ready:
            return "" if self._proc.poll() is None else None
        try:
            data = os.read(self._fd, 4096)
        except OSError:
            return None
        return data.decode("utf-8", "replace") if data else None

    def write(self, text: str) -> None:
        if self._windows:
            self._proc.write(text)
        else:
            os.write(self._fd, text.encode("utf-8"))

    def exit_code(self) -> Optional[int]:
        if self._windows:
            return None if self._proc.isalive() else self._proc.exitstatus
        return self._proc.poll()

    def kill(self) -> None:
        try:
            if self._windows:
                self._proc.terminate(force=True)
            else:
                self._proc.kill()
                self._proc.wait(timeout=5)
        except Exception:  # noqa: BLE001 - already gone
            pass
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


class SignInFlow:
    """One guided sign-in: start, then the link (and a code box if the page
    shows one), then done, failed or cancelled.

    Runs the engine on its own thread. :meth:`state` is all a page sees:
    never the screen, never the token. ``store_token`` is called once, with
    the token, and the token is forgotten as soon as it returns.
    """

    def __init__(self, engine: str, argv: List[str], env: Mapping[str, str], cwd: str, *,
                 store_token: Optional[Callable[[str], None]] = None,
                 succeeded: Optional[Callable[[], bool]] = None,
                 after: Optional[Callable[[], None]] = None,
                 device_code: bool = False, limit: float = SIGN_IN_LIMIT_S,
                 terminal_factory: Optional[Callable[..., Any]] = None):
        self.engine = engine
        self._argv = list(argv)
        self._env = dict(env)
        self._cwd = cwd
        self._store_token = store_token
        self._succeeded = succeeded
        self._after = after
        self._limit = limit
        self._terminal_factory = terminal_factory or _Terminal
        self._parser = _Parser(engine)
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._state = "starting"
        self._message: Optional[str] = None
        self._device_code = device_code
        self._terminal = None
        self._thread = threading.Thread(target=self._run, name=f"wimi-signin-{engine}",
                                        daemon=True)

    def start(self) -> "SignInFlow":
        self._thread.start()
        return self

    def state(self) -> Dict[str, Any]:
        with self._lock:
            out = {"engine": self.engine, "state": self._state,
                   "link": self._parser.link, "user_code": self._parser.user_code,
                   "code_box": bool(self._parser.code_box), "message": self._message}
        if self._device_code and out["user_code"]:
            out["hint"] = DEVICE_CODE_SENTENCE
        return out

    def submit_code(self, code: str) -> None:
        """The code the page shows, pasted by the student. Optional: the
        browser's callback usually completes the sign-in with none."""
        code = (code or "").strip()
        if not code or len(code) > 512 or any(ch in code for ch in "\r\n\x1b"):
            raise SignInError("Paste the code the sign-in page shows, then press Send code.")
        terminal = self._terminal
        if terminal is None or self._state not in ("starting", "waiting"):
            raise SignInError("This sign-in has ended. Start it again.")
        terminal.write(code + "\r")

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float = None) -> Dict[str, Any]:
        self._thread.join(timeout)
        return self.state()

    def _finish(self, state: str, message: Optional[str] = None) -> None:
        with self._lock:
            self._state = state
            self._message = message
        logger.info("%s sign-in ended: %s", self.engine, state)

    def _run(self) -> None:
        deadline = time.monotonic() + self._limit
        try:
            self._terminal = self._terminal_factory(self._argv, self._env, self._cwd)
        except Exception as exc:  # noqa: BLE001
            logger.info("%s sign-in did not start: %s", self.engine, type(exc).__name__)
            self._finish("failed", f"WIMI could not start {ENGINE_LABELS[self.engine]} to "
                                   f"sign in. Check it in Settings, then try again.")
            return
        terminal = self._terminal
        stored = False
        written_at = None
        try:
            while True:
                if self._cancel.is_set():
                    self._finish("cancelled", "The sign-in was cancelled. Nothing was saved.")
                    return
                if time.monotonic() > deadline:
                    self._finish("failed", "The sign-in took longer than five minutes, so "
                                           "WIMI ended it. Nothing was saved. Try again.")
                    return
                chunk = terminal.read(0.2)
                if chunk is None:
                    break
                if chunk:
                    self._parser.feed(chunk)
                    with self._lock:
                        if self._state == "starting" and (self._parser.link
                                                         or self._parser.user_code):
                            self._state = "waiting"
                if self._parser.token_bad:
                    self._finish("failed", "WIMI could not read the sign-in's result, so "
                                           "nothing was saved. Try again.")
                    return
                # #1265: a Codex sign-in's outcome is its new ``auth.json``,
                # not the program's end. Claude's ends on the token it prints;
                # Codex's waited for the terminal to report the end and an
                # exit code of 0, and on Windows (ConPTY through pywinpty)
                # neither is reliably seen, so the sign-in finished in the
                # browser while the page waited on, never redrawn.
                if self.engine == CODEX and self._codex_written():
                    if written_at is None:
                        written_at = time.monotonic()
                    elif (terminal.exit_code() is not None
                          or time.monotonic() - written_at >= CODEX_SETTLE_S):
                        self._finish_done()
                        return
                if self._parser.token is not None and not stored:
                    token, self._parser.token = self._parser.token, None
                    try:
                        if self._store_token is not None:
                            self._store_token(token)
                    except Exception as exc:  # noqa: BLE001 - never chain: it may carry it
                        del token
                        message = str(exc) if isinstance(exc, (SignInError,)) else (
                            "This computer's credential store did not accept the "
                            "sign-in, so nothing was saved. If it asked to be "
                            "unlocked, unlock it and try again.")
                        logger.info("%s sign-in not stored: %s", self.engine,
                                    type(exc).__name__)
                        self._finish("failed", message)
                        return
                    del token
                    stored = True
                    self._finish_done()
                    return
            code = terminal.exit_code()
            # The new file is the outcome whatever the exit code says: on
            # Windows the code of a program that has ended can read as None.
            if self.engine == CODEX and (self._codex_written() if self._succeeded is not None
                                         else code == 0):
                self._finish_done()
                return
            self._finish("failed", f"The sign-in did not finish (the program ended"
                                   f"{'' if code is None else f' with code {code}'}). "
                                   f"Nothing was saved. Try again.")
        except Exception as exc:  # noqa: BLE001 - a sentence, never the screen
            logger.info("%s sign-in stopped: %s", self.engine, type(exc).__name__)
            self._finish("failed", "The sign-in stopped unexpectedly. Nothing was saved. "
                                   "Try again.")
        finally:
            self._parser.forget()
            terminal.kill()

    def _codex_written(self) -> bool:
        if self._succeeded is None:
            return False
        try:
            return bool(self._succeeded())
        except OSError:
            return False

    def _finish_done(self) -> None:
        if self._after is not None:
            try:
                self._after()
            except Exception as exc:  # noqa: BLE001
                logger.info("%s sign-in follow-up failed: %s", self.engine,
                            type(exc).__name__)
        self._finish("done", f"Signed in with {PLAN_NAMES[self.engine]}.")


def _file_mark(path: Path) -> Optional[tuple]:
    """Which file is at ``path`` (never its content), or ``None``."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


def start_sign_in(ctx: SignInContext, engine: str, program: str, scope: str, *,
                  device_code: bool = False,
                  terminal_factory: Optional[Callable[..., Any]] = None,
                  limit: float = SIGN_IN_LIMIT_S) -> SignInFlow:
    """*Sign this profile in separately* (``scope='profile'``) or *Sign this
    computer in through WIMI* (``scope='computer'``).

    Claude runs ``claude setup-token`` and its token goes to the key store at
    the profile's or the computer's account. Codex runs ``codex login`` (or
    ``--device-auth``) with ``CODEX_HOME`` at the profile's folder or the
    computer's, file store. On success a profile sign-in becomes this
    profile's choice, and so does a computer sign-in unless the profile is
    signed in separately."""
    if scope not in (CHOICE_PROFILE, CHOICE_COMPUTER):
        raise SignInError("Choose how this profile signs in.")
    if scope == CHOICE_PROFILE:
        folder = profile_dir(ctx.app_data_dir, ctx.profile_uuid, engine)
        owner = ctx.profile_uuid
    else:
        folder = computer_dir(ctx.app_data_dir, ctx.device_id, engine)
        owner = computer_owner(ctx.device_id)
        if engine == CODEX and folder.is_dir() and not (folder / "auth.json").exists():
            # Files a sign-out could not remove (#1232): no sign-in is there
            # to lose, and the new one must not inherit the old one's state.
            _stop_codex_engines(folder)
            if _clear_computer_home(folder):
                raise SignInError(
                    "Some of ChatGPT's working files in WIMI's folder are still in "
                    "use. Close any other WIMI window and try again.")
    folder.mkdir(parents=True, exist_ok=True)
    env = scrubbed_environment(ctx.env)

    def chosen():
        if scope == CHOICE_PROFILE or not _profile_present(ctx, engine):
            _write_choice(ctx, engine, scope,
                          SOURCE_WIMI if scope == CHOICE_COMPUTER else None)

    if engine == CLAUDE:
        if not ctx.keystore.available():
            from .keystore import NO_STORE_MESSAGE  # noqa: PLC0415
            raise SignInError(NO_STORE_MESSAGE)
        env["CLAUDE_CONFIG_DIR"] = str(folder)

        def store(token: str) -> None:
            ctx.keystore.set(owner, "claude_plan", token)

        return SignInFlow(CLAUDE, [program, "setup-token"], env, str(folder),
                          store_token=store, after=chosen, limit=limit,
                          terminal_factory=terminal_factory).start()

    if scope == CHOICE_PROFILE:
        # Never sign in through a link: that would write into the
        # computer's or the student's own file. And never over a name the
        # computer's sign-in left: ``codex login`` first signs out whatever
        # is there, which would revoke the computer's sign-in (#1220).
        if read_choice(ctx, CODEX) == CHOICE_COMPUTER:
            _drop_computer_name(ctx.app_data_dir, ctx.profile_uuid, CODEX)
        else:
            _drop_links(ctx, CODEX)
    env["CODEX_HOME"] = str(folder)
    argv = [program, "login", "-c", 'cli_auth_credentials_store="file"']
    if device_code:
        argv.append("--device-auth")
    auth = folder / "auth.json"
    before = _file_mark(auth)

    def written() -> bool:
        # A new ``auth.json``, not one left from before this sign-in
        # (``codex login`` replaces it), so a sign-in that did not finish is
        # never read as one that did.
        mark = _file_mark(auth)
        return mark is not None and mark != before

    return SignInFlow(CODEX, argv, env, str(folder), succeeded=written, after=chosen,
                      device_code=device_code, limit=limit,
                      terminal_factory=terminal_factory).start()
