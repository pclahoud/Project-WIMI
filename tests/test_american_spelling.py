"""WIMI's student-facing copy is American English (#1070).

The owner's decision, 2026-11-19 (#1070 comment 14418): *American
throughout*. One sweep converted every British form a student could read --
page markup, the strings the page scripts paint, CSS ``content:`` values,
the student manual, the import format guide, the exam templates -- and this
file is what keeps them from coming back. The owner extended it on #831
(comment 14442, 2026-11-19): a checkbox is checked and unchecked, never
ticked, so "tick" in that sense is one of the British forms below. It is a test rather than a ninth
``scripts/check_*.py`` gate on purpose: the gate list is counted in
CLAUDE.md, and a spelling rule does not need a build step.

WHAT IT READS, AND WHAT IT DELIBERATELY DOES NOT
-----------------------------------------------

The developer-facing prose in this repository (code comments, docstrings,
CLAUDE.md, planning documents) is British and is NOT in scope: the decision
was about what a student reads. So the scanner reads only the text that can
reach the screen:

* **JavaScript**: string and template literals only. Comments are skipped
  by a small tokenizer, which also steps over regular expression literals,
  because ``//`` inside a string or a ``'`` inside a regex is exactly how a
  quote-pairing reader desynchronises and starts reading code as text
  (#396's lesson). ``test_the_js_reader_skips_comments_and_keeps_strings``
  is that reader's own control.
* **HTML**: text nodes, inline scripts (through the same tokenizer), and
  the attributes a student reads (``title``, ``aria-label``,
  ``placeholder``, ``alt`` and the like). Comments, ids, classes and URLs
  are not copy. The generated ``help*.html`` pages are skipped because
  their markdown is read directly.
* **CSS**: ``content:`` values only. Property names and classes are code.
* **Markdown**: the whole chapter, HTML comments included, because a
  chapter's ``<!-- tour ... -->`` blocks are the tour's step text.
* **JSON**: every string value in the exam templates.
* **Python**: string literals (not docstrings, not comments) in the modules
  whose strings reach the page -- see ``PYTHON_UI_MODULES``.

Code identifiers, data keys, stored values and migration modules are out of
scope by construction: the scanner never reads an identifier, and the
migrations are not in the list.
"""
from __future__ import annotations

import io
import json
import re
import tokenize
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# The British forms. Each entry is a whole-word pattern, case-insensitive.
# ---------------------------------------------------------------------------

_OUR_STEMS = (
    "colour", "favour", "behaviour", "honour", "neighbour", "flavour",
    "labour", "humour", "rumour", "savour", "endeavour", "armour", "harbour",
    "vapour", "odour", "valour", "clamour", "parlour", "rigour", "splendour",
    "tumour", "saviour", "candour", "ardour", "fervour", "vigour",
    "demeanour",
)
_RE_STEMS = (
    "centre", "metre", "litre", "fibre", "theatre", "calibre", "spectre",
    "sombre", "lustre", "meagre", "sabre", "manoeuvre",
)
# -ise words that are spelled -ise in American English too. Matched on the
# stem left after the suffix comes off ("promising" -> "promis").
_GENUINE_ISE_STEMS = frozenset("""
    promis surpris premis compromis enterpris exercis advis devis revis
    supervis televis improvis compris surmis demis franchis merchandis
    advertis despis chastis disguis guis ris aris uprais rais prais apprais
    brais nois pois precis concis excis incis circumcis treatis paradis
    expertis cris chemis repris appris valis anis turquois tortois porpois
    mortis
""".split())

BRITISH_PATTERNS = [
    re.compile(r"\b(?:%s)(?:s|ed|ing|ful|fully|less|able|ably|ite|ites|ism|er|ers)?\b"
               % "|".join(_OUR_STEMS), re.I),
    re.compile(r"\b(?:%s)(?:s|d)?\b" % "|".join(_RE_STEMS), re.I),
    re.compile(r"\bcentring\b", re.I),
    re.compile(r"\b(?:analys|paralys|catalys|dialys)(?:e|ed|ing)\b", re.I),
    re.compile(r"\bparalyses\b", re.I),
    re.compile(r"\bpractis(?:e|es|ed|ing)\b", re.I),
    re.compile(r"\b(?:catalogue|analogue)(?:s|d)?\b", re.I),
    re.compile(r"\b(?:judgement|acknowledgement)s?\b", re.I),
    re.compile(r"\b(?:licence|defence|offence|pretence)s?\b", re.I),
    re.compile(r"\b(?:cancell|labell|travell|modell|levell|signall|totall"
               r"|fuell|counsell|channell|tunnell|quarrell|diall|marvell)"
               r"(?:ed|ing|er|ers|able|ous)\b", re.I),
    re.compile(r"\b(?:enrolment|fulfil|fulfils|fulfilment|skilful|wilful"
               r"|instalment|jewellery)\b", re.I),
    re.compile(r"\bgrey(?:s|ed|er|est|ing|ish|ness)?\b", re.I),
    re.compile(r"\b(?:programme|cheque|tyre|storey|mould|sceptic\w*"
               r"|artefact|aluminium|tonne|draught)s?\b", re.I),
    re.compile(r"\b\w*(?:haem|anaem|ischaem|leukaem|oedem|oesoph|paediat"
               r"|orthopaed|gynaec|anaesth|oestr)\w*\b", re.I),
    re.compile(r"\b\w*(?:rrhoea|pnoea)\b|\b(?:coeliac|foetus|foetal)\b", re.I),
    re.compile(r"\b(?:whilst|amongst|learnt|spelt|maths|focussed|focussing"
               r"|speciality|ageing|fortnight|fortnightly|cosy)\b", re.I),
    re.compile(r"\bper cent\b", re.I),
    # "Tick" for a checkbox (#831 comment 14442, owner 2026-11-19): a
    # student checks and unchecks a box, and a tick box is a checkbox. A
    # hyphen on either side is a class name (band-tick, dt-tick-labels),
    # never copy, so it is not matched. No other sense of "tick" (a timer,
    # the autosave, a chart axis) reaches student-facing text today; if one
    # ever does, it goes in EXEMPT as a whole literal with its reason.
    re.compile(r"(?<![-\w])(?:un)?tick(?:ed|s|ing)?(?![-\w])", re.I),
]
_ISE = re.compile(r"\b([a-z]+is)(e|es|ed|ing|ation|ations|er|ers)\b", re.I)


def british_words(text: str):
    """[(offset, word)] for every British form in ``text``."""
    found = []
    for pattern in BRITISH_PATTERNS:
        for m in pattern.finditer(text):
            found.append((m.start(), m.group(0)))
    for m in _ISE.finditer(text):
        word = m.group(0)
        stem = m.group(1)[:-2].lower() + "is"
        low = word.lower()
        if low.endswith("wise") or low.endswith("wises"):
            continue                     # otherwise, likewise, pairwise
        if stem in _GENUINE_ISE_STEMS:
            continue
        if low in ("this", "his", "is"):
            continue
        found.append((m.start(), word))
    # Two patterns can match one word ("practised" is -ise as well).
    found = sorted(set(found))
    return found


# ---------------------------------------------------------------------------
# Exemptions. A string literal that is spelled the British way and is NOT
# copy: a stored value, a data key, a class name or an anchor id, which the
# decision does not reach (renaming one is a schema or API change, not a
# spelling fix). Each is matched against the WHOLE literal, never a word
# inside a sentence, so "Download cancelled" in a toast is still caught
# while the status value 'cancelled' is not. Every entry must still match
# something (test_every_exemption_still_matches_something), or it is dead
# and goes.
# ---------------------------------------------------------------------------

EXEMPT = {
    "cancelled": (
        "a stored value: planned_sessions.status is CHECKed to "
        "('planned','started','skipped','cancelled') by m033, a migration "
        "(its checksum is fixed), and the job and recording replies carry a "
        "'cancelled' key or state the page compares against. The page shows "
        "'canceled' in its place (calendar.js)"),
    "cancelling": (
        "dictation.js's internal state name, compared and never painted"),
    "centre": (
        "subject_map.js's node kind and roving-focus key, never painted; the "
        "node's text is the subject's name"),
    "deep-dive-map-node-centre": (
        "a CSS class name (subject_map.js, subject_map.css)"),
    "data-coloured": (
        "an attribute name calendar.js sets and calendar.css selects on"),
    "analytics-sunburst-centre": (
        "a tour anchor id (data-tour-anchor in analytics_dashboard.html), "
        "copied into tour_steps.js by check_manual_sync.py"),
    "quantisation": (
        "a key of the speech model's spec in the getSttModels reply "
        "(bridge_domains/stt.py), read by code, not painted"),
    "licence": (
        "a key of the same reply; the page paints its value, an SPDX-style "
        "licence name, not the key"),
    "materialised": (
        "a key of an accepted plan proposal's result "
        "(proposal_ops_plans.py), read by its undo, never painted"),
}


# ---------------------------------------------------------------------------
# Readers. Each returns [(line_number, text)] of the text a student can read.
# ---------------------------------------------------------------------------

_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_KEYWORDS = ("return", "typeof", "case", "in", "of", "delete", "void",
                   "throw", "new", "else", "do", "yield", "await")


def js_strings(src: str, base_line: int = 1):
    """Every string and template-literal text in ``src``, with its line.

    A small tokenizer rather than a regex, because the regex version of
    this pass desynchronises on an apostrophe in a comment (#396). It skips
    ``//`` and ``/* */`` comments and regular expression literals, and it
    follows ``${...}`` back into code so a template's expressions are not
    read as text.
    """
    out = []
    i, n = 0, len(src)
    stack = []          # brace depth inside each open ${...}
    last_sig = ""       # last significant code character, for regex detection
    last_word = ""

    def line_at(pos):
        return base_line + src.count("\n", 0, pos)

    def read_template(i):
        """From just after a backtick; returns (index, entered_expression)."""
        start = i
        while i < n:
            ch = src[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                out.append((line_at(start), src[start:i]))
                return i + 1, False
            if ch == "$" and i + 1 < n and src[i + 1] == "{":
                out.append((line_at(start), src[start:i]))
                stack.append(0)
                return i + 2, True
            i += 1
        out.append((line_at(start), src[start:]))
        return n, False

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/" and nxt == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch in "'\"":
            start = i + 1
            j = start
            while j < n and src[j] != ch and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append((line_at(start), src[start:j]))
            i = j + 1
            last_sig, last_word = ch, ""
            continue
        if ch == "`":
            i, _ = read_template(i + 1)
            last_sig, last_word = "`", ""
            continue
        if ch == "/":
            if (not last_sig or last_sig in _REGEX_PRECEDERS
                    or last_word in _REGEX_KEYWORDS):
                j = i + 1
                in_class = False
                while j < n and src[j] != "\n":
                    c = src[j]
                    if c == "\\":
                        j += 2
                        continue
                    if c == "[":
                        in_class = True
                    elif c == "]":
                        in_class = False
                    elif c == "/" and not in_class:
                        break
                    j += 1
                i = j + 1
                while i < n and (src[i].isalpha()):
                    i += 1          # flags
                last_sig, last_word = ")", ""
                continue
            i += 1
            last_sig, last_word = "/", ""
            continue
        if stack and ch == "{":
            stack[-1] += 1
        elif stack and ch == "}":
            if stack[-1] == 0:
                stack.pop()
                i, _ = read_template(i + 1)
                last_sig, last_word = "`", ""
                continue
            stack[-1] -= 1
        if ch.isalnum() or ch in "_$":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            last_word = src[i:j]
            last_sig = "a"
            i = j
            continue
        last_sig, last_word = ch, ""
        i += 1
    return out


# Attributes whose value a student reads. Everything else (id, class, href,
# src, data-* keys, aria-labelledby's idref, event handlers) is code.
_READ_ATTRS = {
    "title", "aria-label", "aria-description", "aria-roledescription",
    "aria-valuetext", "placeholder", "alt", "label", "value", "content",
    "data-tooltip", "data-tip", "data-title", "data-label", "data-confirm",
}
_JS_TYPES = ("", "text/javascript", "module", "application/javascript")


class _HtmlReader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self._raw = None        # ("script"|"style"|"text", start_line)

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        for name, value in attrs:
            if value and name in _READ_ATTRS:
                self.out.append((line, value))
        if tag == "script":
            kind = dict(attrs).get("type", "") or ""
            self._raw = ("script" if kind in _JS_TYPES else "text", line)
        elif tag == "style":
            self._raw = ("style", line)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._raw = None

    def handle_data(self, data):
        line = self.getpos()[0]
        if self._raw is None:
            self.out.append((line, data))
        elif self._raw[0] == "script":
            self.out.extend(js_strings(data, base_line=line))
        elif self._raw[0] == "style":
            self.out.extend(css_content(data, base_line=line))
        else:
            self.out.append((line, data))   # e.g. an embedded markdown guide


def html_text(src: str):
    reader = _HtmlReader()
    reader.feed(src)
    reader.close()
    return reader.out


_CSS_CONTENT = re.compile(r"""content\s*:\s*(["'])(.*?)\1""", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def css_content(src: str, base_line: int = 1):
    src = _CSS_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), src)
    return [(base_line + src.count("\n", 0, m.start()), m.group(2))
            for m in _CSS_CONTENT.finditer(src)]


_TOUR_ID_LINE = re.compile(r"^\s*(anchor|page):\s*\S+\s*$")


def markdown_text(src: str):
    """Every line, except a tour block's ``anchor:`` and ``page:`` lines,
    which name an element id and a route rather than say anything."""
    return [(n, line) for n, line in enumerate(src.splitlines(), 1)
            if not _TOUR_ID_LINE.match(line)]


def json_strings(src: str):
    out = []

    def walk(node):
        if isinstance(node, str):
            out.append((0, node))
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(json.loads(src))
    return out


def python_strings(src: str):
    """String literals that are not docstrings (a docstring is a statement)."""
    out = []
    tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    prev = None
    for tok in tokens:
        if tok.type == tokenize.STRING or tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
            is_docstring = (tok.type == tokenize.STRING and (
                prev is None or prev.type in (tokenize.NEWLINE, tokenize.INDENT,
                                              tokenize.DEDENT, tokenize.NL)))
            if not is_docstring:
                out.append((tok.start[0], tok.string))
        if tok.type not in (tokenize.COMMENT, tokenize.NL):
            prev = tok
    return out


# ---------------------------------------------------------------------------
# What is read.
# ---------------------------------------------------------------------------

# Python modules whose strings reach the page as copy: bridge error
# messages, the weight card's sentences, the import planner's warnings.
PYTHON_UI_MODULES = (
    "src/app/bridge_domains",
    "src/database/domains/_weight_statement.py",
    "src/database/domains/_points_lost.py",
    "src/database/domains/subject_import.py",
    "src/database/domains/subject_restore.py",
    "src/database/domains/exam_contexts.py",
    "src/database/domains/preferences.py",
    "src/database/proposal_ops_plans.py",
)


def _is_generated_help_page(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return rel.startswith("src/web/html/") and (
        name == "help.html" or name.startswith("help_"))


def student_facing_files(root: Path = REPO_ROOT):
    """[(relative_path, reader)] for every file this rule covers."""
    files = []
    web = root / "src" / "web"
    for path in sorted(web.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or "/lib/" in rel or rel.endswith(".min.js"):
            continue
        if path.suffix == ".js":
            files.append((rel, js_strings))
        elif path.suffix == ".html":
            if not _is_generated_help_page(rel):
                files.append((rel, html_text))
        elif path.suffix == ".css":
            files.append((rel, css_content))
        elif path.suffix == ".json":
            files.append((rel, json_strings))
        elif path.suffix == ".md":
            files.append((rel, markdown_text))
    for path in sorted((root / "docs" / "manual").glob("*.md")):
        files.append((path.relative_to(root).as_posix(), markdown_text))
    guide = root / "docs" / "examples" / "subject_tree_import_format.md"
    if guide.exists():
        files.append((guide.relative_to(root).as_posix(), markdown_text))
    for entry in PYTHON_UI_MODULES:
        target = root / entry
        paths = sorted(target.glob("*.py")) if target.is_dir() else [target]
        for path in paths:
            if path.exists():
                files.append((path.relative_to(root).as_posix(), python_strings))
    return files


def find_british(root: Path = REPO_ROOT):
    """([rel:line: word], files_read)."""
    offenders = []
    files = student_facing_files(root)
    for rel, reader in files:
        text = (root / rel).read_text(encoding="utf-8")
        for line, chunk in reader(text):
            if _literal(chunk) in EXEMPT:
                continue
            for _, word in british_words(chunk):
                offenders.append(f"{rel}:{line}: {word}")
    return offenders, len(files)


def _literal(chunk: str) -> str:
    """A Python literal's quotes come with its token; a JS one's do not."""
    text = chunk.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------

def test_student_facing_copy_is_american():
    offenders, files_read = find_british()
    # Self-counting: a scanner that read nothing would also find nothing.
    assert files_read >= 150, (
        f"only {files_read} files were read; the scan is looking in the "
        f"wrong place and its clean result means nothing")
    assert offenders == [], (
        "British spelling in student-facing copy, which #1070 settled as "
        "American throughout:\n" + "\n".join(offenders))


def _plant(tmp_path: Path, rel: str, text: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_planted_british_word_fails(tmp_path):
    """The negative control, once per reader."""
    _plant(tmp_path, "src/web/js/planted.js",
           "// a comment about colour is fine\n"
           "const msg = 'Pick a colour';\n"
           "if (s === 'cancelled') toast('Download cancelled');\n")
    _plant(tmp_path, "src/web/html/planted.html",
           '<p title="Your favourite behaviour">Centre</p>\n')
    _plant(tmp_path, "src/web/css/planted.css",
           '.x::after { content: "greyed out"; }\n')
    _plant(tmp_path, "docs/manual/99_planted.md",
           "You practised this and it was cancelled.\n"
           "Tick the box, or leave it unticked. The tick box is checked.\n"
           "A class name like band-tick or dt-tick-labels is not copy.\n")
    _plant(tmp_path, "src/database/domains/_weight_statement.py",
           '"""A docstring about colour is fine."""\n'
           'MESSAGE = "We could not organise that"\n')

    offenders, files_read = find_british(tmp_path)

    words = sorted(o.rsplit(": ", 1)[1].lower() for o in offenders)
    # The stored value 'cancelled' is exempt as a whole literal; the same
    # word inside the toast's sentence is not.
    assert words == ["behaviour", "cancelled", "cancelled", "centre", "colour", "favourite",
                     "greyed", "organise", "practised", "tick", "tick",
                     "unticked"], offenders
    assert "src/web/js/planted.js:3: cancelled" in offenders
    assert files_read == 5
    assert "src/web/js/planted.js:2: colour" in offenders


def test_the_js_reader_skips_comments_and_keeps_strings():
    """The reader's own control: #396 desynchronised on an apostrophe."""
    src = (
        "// the runtime's own colour, in a comment\n"
        "const re = /'colour'/g;\n"
        "/* a block comment's colour */\n"
        "const a = 'first';\n"
        "const b = `before ${f({x: 'inner'})} after`;\n"
        "const c = x / 2; const d = \"last\";\n"
    )
    texts = [t for _, t in js_strings(src)]
    assert texts == ["first", "before ", "inner", " after", "last"], texts


def test_check_is_not_flagged_and_tick_is():
    """#831 comment 14442: check/uncheck is the American form; tick is not."""
    assert british_words("Check the box, or leave it unchecked. A checkbox, "
                         "a check mark, band-tick, dt-tick-labels.") == []
    assert [w for _, w in british_words("Untick it; ticking it; Ticks.")] == [
        "Untick", "ticking", "Ticks"]


def test_genuine_ise_words_are_not_flagged():
    text = ("Otherwise a promise, a surprise and an exercise; we advise, "
            "revise and supervise. The premise is precise. Raising it.")
    assert british_words(text) == []


def test_every_exemption_still_matches_something():
    """An exemption nobody re-checks outlives its reason."""
    seen = set()
    for rel, reader in student_facing_files():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for _, chunk in reader(text):
            literal = _literal(chunk)
            if literal in EXEMPT and british_words(literal):
                seen.add(literal)
    stale = sorted(set(EXEMPT) - seen)
    assert stale == [], (
        f"these exemptions no longer match anything and should be removed: "
        f"{stale}")
