# Licence texts conveyed with a WIMI build

These are **verbatim** licence texts. They are copied from a canonical source,
never written from memory, never paraphrased, and never reflowed — a licence
that has been "tidied" is no longer the licence it claims to be.

`scripts/stage_license_files.py` copies them into `dist/<name>/` at build time,
and `scripts/check_bundled_licenses.py` is the CI gate that stops them drifting.

| file | what it is | where it came from |
|---|---|---|
| `../LICENSE` | GNU GPL v3 — **WIMI's own licence** | the FSF text, added by `58e5964` (#195 (d)) |
| `LGPL-3.0.txt` | GNU LGPL v3 — Qt 6 and QtWebEngine | the `PyQt6-Qt6` wheel's own `LICENSE` |
| `Windows-Terminal-MIT.txt` | MIT — Microsoft's `conpty.dll` and `OpenConsole.exe`, carried by pywinpty. **Windows builds only** | `microsoft/terminal` `LICENSE` at `dc8ae365847d41f62d1ebca93815bb00959bc12f` (tag v1.25.2733.0), CRLF as published; the binaries are the NuGet package Microsoft.Windows.Console.ConPTY 1.25.260930003 (#1193 Wave 5) |
| `winpty-MIT.txt` | MIT — winpty 0.4.3's `winpty.dll` and `winpty-agent.exe`, carried by pywinpty. **Windows builds only** | `rprichard/winpty` `LICENSE` at `3e1ab962d5262dd76159870c6dc0724927ca6a9d` (tag 0.4.3) (#1193 Wave 5) |

## Why the LGPL text is taken from the wheel rather than fetched

`PyQt6-Qt6` and `PyQt6-WebEngine-Qt6` carry the Qt binaries that actually get
bundled (CLAUDE.md records this under the build gate: they were unpinned until a
drifted Windows machine shipped Chromium 134 while every test ran 130). Both
wheels ship the **same** LGPL-3.0 text — byte-identical, sha256
`6c671e29…58edd4e` — so taking it from there means the text WIMI conveys is the
one the shipped binaries themselves declare, and the gate can prove that rather
than trusting a download.

## GPL-3.0 is not optional even though WIMI is not LGPL

LGPL-3.0 is **not a standalone licence**. Its own first operative sentence:

> This version of the GNU Lesser General Public License incorporates the terms
> and conditions of version 3 of the GNU General Public License, supplemented by
> the additional permissions listed below.

So a build conveying LGPL components must convey the GPL-3.0 text too. Here that
costs nothing extra — WIMI is GPL-3.0, so the root `LICENSE` serves both roles —
but it is the reason `LGPL-3.0.txt` must never be shipped *alone*, and the gate
checks for both.

## What is deliberately not here

- **whisper.cpp's MIT licence.** It already rides along in
  `vendor/whisper/<platform>/LICENSE`, put there by `scripts/fetch_whisper.py`.
  Copying it here would create a second copy to drift.
- **TinyMCE, KaTeX, D3, Fuse.js, Pillow and the rest.** Their licences are named
  in Settings → About, which is WIMI's Appropriate Legal Notices under GPL-3.0
  §5(d) (#195, owner's decision (a)); TinyMCE additionally ships its own
  `notices.txt` beside its licence. Only the two texts a *copyleft* obligation
  requires in full are conveyed as files.
  The exception is pywinpty's four console programs on Windows (#1193 Wave 5,
  owner's answer (a)): the wheel conveys only pywinpty's own text, so the
  upstream MIT texts of Windows Terminal and winpty are staged here, Windows only.
  The source URL and commit of each are beside `WINDOWS_ONLY_LICENSE_FILES` in
  `scripts/stage_license_files.py`.
