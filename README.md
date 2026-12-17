# WIMI, Why I Missed It

A metacognitive exam preparation tool. WIMI records *why* you miss questions rather than only that you missed them. Log every wrong answer with a structured reflection, tag it against your exam's content outline, and the analytics show you which parts of your preparation are weak.

Built for high-stakes standardized exams. USMLE, NBME shelf exams, MCAT, SAT, ACT, GRE, LSAT and CPA ship as templates, and it works for any exam you can describe as a subject hierarchy.

![The analytics dashboard, showing the overview cards and the by-subject sunburst](assets/screenshots/analytics-dashboard.png)

## Why

Reviewing a practice test usually stops at "I got 12 wrong." For each miss, WIMI records what you picked, what was right, why you got it wrong, and what kind of mistake it was. A knowledge gap, a misread stem, time pressure, second-guessing.

Over hundreds of entries those counts separate the topics you never learned from the ones you know and keep losing anyway. The dashboard weighs both against how heavily each topic counts on your exam, so a weak topic worth 2% of the test ranks below a middling one worth 15%.

![The entry form, with the question, both answers, the reflection and the error-type tags](assets/screenshots/entry-form.png)

## Features

- **Structured mistake entry.** A session-based workflow with rich text, tables, math through KaTeX, image attachments, fuzzy subject search and autosave.
- **Multi-dimensional exam models.** Tag one question along several axes at once. USMLE-style exams use organ system, physician task and discipline together.
- **Content-outline weighting.** Subject hierarchies are directed acyclic graphs with a weight on every edge. A Hamilton largest-remainder allocator turns those weights into question counts, it checks whether your targets are feasible, and it handles variable-length adaptive exams.
- **Analytics dashboard.** A D3.js sunburst, cross-dimension heatmaps, activity trends, streak tracking, and a quadrant chart plotting weakness against exam weight. It also flags recurring patterns and suggests what to study.
- **Difficulty and time spent.** A card on the dashboard and on each subject's deep dive sorts your mistakes into hard or easy and fast or slow, against your own median time on the exam, with a scatter of every entry. Pick error types to see where they fall, or pick *No error type* to find mistakes you have not tagged yet, and click any group to open exactly those entries.
- **Ten built-in exam templates.** USMLE Step 1 and Step 2 CK, NBME shelf exams, MCAT, SAT, ACT, GRE, LSAT and CPA. Edit any of them after you pick one.
- **Assignable notes.** An entry can carry several notes, each one attached to a specific subject, and a note can be picked up again from any other entry that shares that subject. Every note you tag with a subject is also collected on that subject's deep-dive page. A note can also stand on its own, with no entry: **Quick note** on the entry form or the deep dive writes one, from the deep dive it can instead go straight onto an entry you pick, and its **Your notes** list keeps every note on its own in one place.
- **Session timer.** Multi-round timing with breaks, and you can import a session you timed somewhere else.
- **Question bank beside the form.** An embedded browser pane holds your question bank next to the entry form. Logins survive between sessions.
- **Speech-to-text.** Dictate a reflection instead of typing it. Transcription runs on your own machine through [whisper.cpp](https://github.com/ggerganov/whisper.cpp), and the speech model downloads the first time you use it.
- **Related topics.** Link one subject to another with a written reason, and edit the reason or type later. Each subject's deep-dive page draws a map of its parents, children and related subjects above the list of your reasons. If you have set up an assistant, **Find related topics** on the entry form asks it to suggest links from your explanation, and each suggestion waits for you to confirm it.
- **Import, export, archive and restore.** Bring a whole exam outline in from a JSON file behind a preview that tells you what will change, write it back out, and restore subjects or whole dimensions after you archive them.
- **Profiles.** Several study profiles on one machine, each one portable as a single `.wimi` file.
- **Folder sync.** Keep one profile in step across your own computers through a folder in whatever cloud client you already run, tested with Box Drive. WIMI writes files into that folder and never talks to a cloud service itself.
- **Plugin system.** Python plugins on the backend, JavaScript and CSS on the frontend, through an API that asks for permissions.
- **An optional assistant.** A side panel where you can ask a model about your own data and have it make changes, such as a note, an entry or a link between subjects. Each change is marked as entered by the assistant and can be undone, and removing anything asks you first. You choose the model: one running on your computer, or a hosted provider under your own key.
- **Local-first.** Everything lives in a SQLite file on your machine. No account, no server, no telemetry. The one exception is the assistant, if you set one up with a hosted provider: it sends what you ask about, and what Find related topics reads, to that provider.

![The tree editor, showing a weighted subject hierarchy with per-edge question counts](assets/screenshots/tree-editor.png)

## Download

The [latest release](https://github.com/pclahoud/Project-WIMI/releases/latest)
ships a Windows build and a macOS build for Apple Silicon. There is no Intel
macOS build and no Linux build. Both downloads are around 200 MB, because WIMI
bundles its own browser engine so that nothing depends on what you already
have installed.

Your work is kept apart from the program: in `~/Library/Application Support/WIMI`
on a Mac and `%LOCALAPPDATA%\WIMI` on Windows. Replacing WIMI does not touch it.
On Windows, keep the whole `WIMI` folder together, because `WIMI.exe` needs the
files beside it.

**Windows.** Unzip and run `WIMI.exe`. SmartScreen warns that the build is
unsigned: choose More info, then Run anyway. Extract somewhere reasonably
shallow. The bundle's deepest internal path is about 111 characters, and
Windows' own extractor skips files silently once a path passes 260.

**macOS.** The download is signed with a Developer ID and notarised by Apple.
Unzip it and open `WIMI.app`. The first time, macOS says it was downloaded from
the internet and asks whether to open it: choose Open. No Terminal step is
needed.

Keep WIMI in `/Applications` if you can. In Documents, Desktop or Downloads,
macOS asks for access to that folder on first launch and no window appears
until you answer, so the app looks hung when it is waiting.

A copy you build yourself without a Developer ID (see below) is ad-hoc signed
instead. macOS refuses such a copy once it has been downloaded, AirDropped or
shared, and offers only Move to Trash and Done. One Terminal step clears it,
once per copy:

```bash
xattr -dr com.apple.quarantine WIMI.app
open WIMI.app
```

An ad-hoc build also writes `First-Launch.command` beside the app, which runs
those two commands: type `bash` and a space in Terminal, drag the file in, and
press Return. Each ad-hoc build gets a fresh code identity, so macOS asks for
folder access again after you replace it.

## Running from source

Requires Python 3.11 or later on Windows or macOS.

```bash
git clone https://github.com/pclahoud/Project-WIMI.git
cd Project-WIMI
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS: source .venv/bin/activate
pip install -r requirements-prod.txt
python run_wimi.py
```

Use a virtual environment. The Qt and Chromium versions are pinned exactly, and a mismatch changes how pages render. Development mode gives you F5 reload and F12 dev tools.

The first launch opens the profile picker, because a fresh install has no profiles and WIMI creates none for you. Create one there and click it to open it; creating a profile does not switch to it. The dashboard then offers the exam wizard, which sets up the exam and the names of its hierarchy levels — not its content outline, so after it finishes you add subjects in the tree editor or import an outline, and picking one of the ten templates does not bring an outline with it. A session comes next, and entries belong to a session. The in-app manual walks through all of it: the **Manual** link is at the top left of the dashboard.

Speech-to-text needs the whisper.cpp binary, which is not committed. When you run from source, fetch it once with `python scripts/fetch_whisper.py`. The build scripts below do this for you.

### Building a standalone executable

```bash
# Windows, produces dist/WIMI/WIMI.exe
build_windows.bat

# macOS on Apple Silicon, produces dist/WIMI/WIMI.app
chmod +x build_macos.sh && ./build_macos.sh
```

Both scripts first check that the active environment matches `requirements-prod.txt` and refuse to build on a mismatch.

![The entry browser, with filters and a card per logged mistake](assets/screenshots/entry-browser.png)

## Architecture

Three layers, all local:

1. **Backend.** Python and SQLite in WAL mode, composed from domain mixins in `src/database/`, with a versioned migration runner.
2. **Bridge.** A PyQt6 WebChannel that exposes `@pyqtSlot` methods to the frontend, in `src/app/`.
3. **Frontend.** HTML, CSS and JavaScript rendered in a QWebEngineView, with D3.js charts and Fuse.js search, in `src/web/`.

The UI test stack in `wimi_test/` drives the real app over the Chrome DevTools Protocol.

## Testing

```bash
pip install -r requirements-test.txt

# Fast suite, skipping the end-to-end UI scenarios
pytest -m "not regression and not slow"

# Everything, including the UI regression scenarios
pytest
```

The UI regression scenarios start the real app, open its window and drive it, so they need a desktop session and take several minutes. pytest enforces 80% coverage on the database layer, so add `--no-cov` when you run a single file or that gate fails the partial run.

## Status

Production-ready for personal use, under active development.

## About this repository

This is a read-only snapshot. Development happens on a private tracker, and
each release is published here as a single squashed commit rather than as
upstream history, so there are no branches to follow and the commit log will
not match the work.

Issues and pull requests here are not monitored. To report a bug, ask a
question or get in touch, email **projectwimi@protonmail.com**. Say what you
expected, what happened, which platform you are on and which version of WIMI
(Settings → About shows it).

The code is [GPL-3.0](LICENSE)-licensed, so fork it, use it and take pieces of
it. If you distribute what you build from it, that has to be GPL-3.0 too, with
source.

## License

Copyright © 2026 pclahoud.

WIMI is free software: you can redistribute it and/or modify it under the
terms of the [GNU General Public License version 3](LICENSE) as published by
the Free Software Foundation.

WIMI is distributed in the hope that it will be useful, but **without any
warranty**; without even the implied warranty of merchantability or fitness
for a particular purpose. See the [GNU General Public License](LICENSE) for
more details.

The licence is GPL-3.0 rather than something permissive because WIMI builds on
PyQt6, whose bindings are `GPL-3.0-only`, and ships TinyMCE under GPL v2 or
later. No permissive licence can cover a binary that combines those. WIMI
bundles other components under their own terms, among them Qt and QtWebEngine
under LGPL v3, Chromium, Pillow, D3, Fuse.js, KaTeX, whisper.cpp and the
Microsoft C++ runtime. The full list, with versions and licences, is in the
app under Settings, then About.
