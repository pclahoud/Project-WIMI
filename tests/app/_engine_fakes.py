"""Fakes for the plan engines' sign-in tests (#1193 Wave 2).

A token-shaped string made here, never a real one; a key store on a dict;
and fake ``claude`` / ``codex`` programs that behave like the measured
engines in a terminal (Wave 0 item 3 and 4).
"""
from __future__ import annotations

import types
from pathlib import Path

from app.assistant.keystore import KeyStore

#: 108 characters, the measured shape; made up, and recognisable in a sweep.
FAKE_TOKEN = "sk-ant-oat01-" + ("FAKETOKENwimiTESTonly_" * 5)[:95]
assert len(FAKE_TOKEN) == 108


class _Backend:
    priority = 5


def fake_keystore():
    store = {}
    module = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, k: store.__setitem__((s, a), k),
        delete_password=lambda s, a: store.pop((s, a)),
        get_keyring=lambda: _Backend(),
        errors=types.SimpleNamespace(NoKeyringError=RuntimeError),
        store=store,
    )
    return KeyStore(module), store


def write_program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def fake_claude(folder: Path, *, token: str = FAKE_TOKEN, wait_for_code: bool = False,
                glue_next_line: bool = True, exit_after: bool = True) -> Path:
    """``claude setup-token`` as measured: a link, the paste hint, then the
    token under its heading, the next line glued on as the terminal draws it
    (spaces as cursor moves)."""
    wait = 'read CODE\n[ "$CODE" = "CODE-1234" ] || exit 3\n' if wait_for_code else ""
    glue = r"\033[1BStore\033[1Cthis\033[1Ctoken" if glue_next_line else r"\nStore this token"
    body = (
        'printf "\\033[2J\\033[HWelcome\\r\\n"\n'
        'printf "Browser didn\'t open? Use the url below\\r\\n'
        'https://claude.ai/oauth/authorize?code=true&state=fake\\r\\n"\n'
        'printf "Paste\\033[1Ccode\\033[1Chere\\033[1Cif\\033[1Cprompted\\r\\n"\n'
        + wait +
        'printf "Long-lived authentication token created\\r\\n"\n'
        'printf "Your OAuth token (valid for 1 year):\\r\\n"\n'
        f'printf "\\033[32m{token}\\033[0m"\n'
        f'printf "{glue}securely\\r\\n"\n'
        + ("" if exit_after else "sleep 30\n")
    )
    return write_program(folder / "claude", body)


def fake_codex(folder: Path, *, device: bool = False, fail: bool = False) -> Path:
    """``codex login`` and ``codex logout``: prints a link (or a device
    code), writes ``auth.json`` in ``$CODEX_HOME``; logout records itself."""
    body = (
        'case "$1" in\n'
        '  login)\n'
        '    printf "Starting local login server on http://localhost:1455\\r\\n"\n'
        '    printf "If your browser did not open, navigate to this URL:\\r\\n'
        'https://auth.openai.com/oauth/authorize?client=fake\\r\\n"\n'
        + ('    printf "Enter this one-time code: WXYZ-12345\\r\\n"\n' if device else "")
        + ('    exit 1\n' if fail else
           '    printf \'{"fake": "sign-in"}\' > "$CODEX_HOME/auth.json"\n    exit 0\n')
        + '  ;;\n'
        '  logout)\n'
        '    echo logout >> "$CODEX_HOME/../logout.log"\n'
        '    exit 0\n'
        '  ;;\n'
        'esac\n'
    )
    return write_program(folder / "codex", body)
