"""The assistant's hands in the question bank pane (#1079).

Owner, 2026-11-21 (#1079 comment 14555): "Yes, full control". This is the GUI
half of the panel's browser-control tools (``mcp_tools.bank_browser``): each
tool hops to the GUI thread through the screen driver
(:meth:`app.screen_driver.ScreenDriver.browser_action`) and lands here, in
:meth:`PaneControl.run`, which answers once through the callback it is given.

**Input is real input where it can be.** A click is a ``QMouseEvent`` move,
press and release sent to the view's focus proxy at the target's measured
centre, so the page sees ``isTrusted`` events with a real hit test, exactly
as a mouse; ``el.click()`` is not used, because it skips the hit test, fires
no pointer or mouse-down events, and passes on an element that is covered.
Typing is one ``QKeyEvent`` press and release per character (the event's text
is the character, so any script arrives), and a key is a ``QKeyEvent`` for one
of :data:`app.browser_control.KEYS`. Measured offscreen on Qt 6.11.2: all
three reach the page as trusted events with the pane hidden, which it is
whenever the assistant panel has the shared slot.

**Scrolling is a script, by decision.** A ``QWheelEvent`` scrolls a hidden
pane by nothing (measured: 0 px hidden, 60 px a notch shown), so ``scroll``
finds the scroll container under the middle of the page (an inner panel, as
question banks use, or the document) and scrolls it with ``scrollBy``. A
scroll changes nothing a site could act on.

Every script here runs in ApplicationWorld, so the page's own scripts cannot
see it, call it or alter it; the found matches and the chosen target are kept
in that world's ``window.__wimiAssist``. Before anything runs, the page is
checked as #1078's read checks it: no page, a local file's tab and an address
that is not a web page are refused. Only the top document is reached: an
element inside a frame is not found, and a click whose point lands on a frame
is refused.

Stop: :meth:`PaneControl.abort` (the screen driver calls it from the panel's
Stop, on this thread) ends the action under way: a page still loading is
stopped, typing stops at the next character, a click not yet sent is not sent.

**The assistant's input is marked while it is sent (#1102 Wave 2).** A loop
run stops the moment the student touches the pane, and the pane's touch
watcher (:class:`app.browser_pane.PaneTouchWatcher`) has to tell the student's
input from this module's, which is just as real to Qt. Every event sent here
goes through :func:`QApplication.sendEvent` inside :func:`synthetic_input`,
and :func:`sending_synthetic_input` is what the watcher reads. That is only
sound because ``sendEvent`` is **synchronous**: the event, and everything Qt
delivers because of it (the propagation to parent widgets included), has
been through every event filter before the call returns. Measured on Qt
6.11.2 offscreen (``tests/app/test_browser_pane_touch_stop.py``): every
mouse press and release and every key press an assistant click, typing and
key produce reaches the application's event filters inside the span. What
arrives after it is QtWebEngine handing a key the page did not use back to
the view's parents as a new, non-spontaneous event (seen only for key
releases), which the watcher ignores. ``postEvent`` would be delivered after
the span closed and read as the student's, which is why
``tests/app/test_browser_pane_touch_source.py`` bans it here and requires
every ``sendEvent`` to sit inside the span.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Optional

from PyQt6.QtCore import QEvent, QPointF, Qt, QTimer, QUrl
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWebEngineCore import QWebEngineScript
from PyQt6.QtWidgets import QApplication

from app.browser_control import KEYS, host_of, looks_irreversible

__all__ = ["PaneControl", "STOPPED_MESSAGE", "TOUCHED_MESSAGE",
           "synthetic_input", "sending_synthetic_input"]

Answer = Callable[[Dict[str, Any]], None]

STOPPED_MESSAGE = "The student pressed Stop, so the assistant stopped there."
#: The answer to an action ended because the student touched the pane while
#: a touch watcher was armed (#1102 Wave 2).
TOUCHED_MESSAGE = ("The student touched the question bank pane, so the "
                   "assistant stopped there.")

#: How deep the assistant's own input sending is nested; above 0 while an
#: event this module sends is being delivered. GUI thread only.
_synthetic_depth = 0


@contextmanager
def synthetic_input() -> Iterator[None]:
    """Mark the events sent inside this block as the assistant's own, so the
    pane's touch watcher does not take them for the student's (#1102 Wave 2).
    Wrap exactly the ``QApplication.sendEvent`` calls, nothing wider: a
    student's press that Qt delivers while the span is open would be missed,
    and only a synchronous send keeps its events inside the span."""
    global _synthetic_depth
    _synthetic_depth += 1
    try:
        yield
    finally:
        _synthetic_depth -= 1


def sending_synthetic_input() -> bool:
    """Whether an event the assistant sent is being delivered right now."""
    return _synthetic_depth > 0

#: How long a navigation is waited for before answering "still loading".
LOAD_WAIT_MS = 20000
#: After a click or a key, how long before the page's state is reported.
SETTLE_MS = 500
#: Between scrolling a target into view and measuring it again.
SCROLL_SETTLE_MS = 150
#: After making a hidden pane's page visible, before acting on it: long
#: enough for Chromium to draw the frame a click is hit-tested against.
WAKE_MS = 250
#: The longest the page is waited for to report itself visible.
WAKE_LIMIT_MS = 2000
#: After a click has settled without reaching its target, how much longer
#: input still on its way is waited for, asking every LANDED_POLL_MS (#1221).
LANDED_WAIT_MS = 1000
LANDED_POLL_MS = 100
#: After drawing a hidden pane's frame, before the click (#1221).
FRAME_SETTLE_MS = 100
#: Characters typed per event-loop turn, so Stop can land between them.
TYPE_CHUNK = 20
#: #1096 (owner, comment 16654: "Click the backdrop once"). A layer counts
#: as a menu's click-away backdrop when it is fixed, sticky or absolute and
#: covers at least this share of the viewport. The backdrop machine B
#: measured covered all of it (894x579); a click-away layer is built with
#: ``inset: 0``, so it is the whole viewport or very nearly. 90% leaves room
#: for one that stops short of a slim fixed bar, while a panel, a cookie bar
#: or a side sheet (a part of the page the student reads, not a layer to be
#: clicked away) stays well under it and is still refused as covered.
BACKDROP_SHARE = 0.9
#: After the click on a backdrop, before the target is measured again, and
#: how long in all the backdrop is given to go (menus slide out).
BACKDROP_SETTLE_MS = 300
BACKDROP_WAIT_MS = 1500

_APP = QWebEngineScript.ScriptWorldId.ApplicationWorld

# The helpers every script starts with. CLICKABLE is what a student can press
# or type into; nameOf is the element's accessible name as a student reads it
# (aria-label, aria-labelledby, a button input's value, a field's label or
# placeholder, an image's alt, else its text).
_PRELUDE = r"""
const S = window.__wimiAssist || (window.__wimiAssist = {matches: [], target: null});
const CLICKABLE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,'
  + '[role=button],[role=link],[role=tab],[role=checkbox],[role=radio],'
  + '[role=menuitem],[role=option],[role=switch],[onclick],'
  + '[contenteditable=""],[contenteditable="true"]';
const TEXTY = ['', 'text', 'search', 'email', 'url', 'tel', 'number', 'password'];
function clean(s) { return String(s || '').replace(/\s+/g, ' ').trim(); }
function visible(el) {
  if (!el || !el.isConnected || !el.getClientRects().length) return false;
  const st = getComputedStyle(el);
  return st.visibility !== 'hidden' && st.display !== 'none';
}
function labelsOf(el) {
  return el.labels && el.labels.length ? clean(el.labels[0].innerText) : '';
}
function nameOf(el) {
  if (!el || el.nodeType !== 1) return '';
  const cut = s => clean(s).slice(0, 160);
  const aria = el.getAttribute('aria-label');
  if (clean(aria)) return cut(aria);
  const by = el.getAttribute('aria-labelledby');
  if (by) {
    const t = by.split(/\s+/).map(id => {
      const x = document.getElementById(id); return x ? (x.innerText || x.textContent) : '';
    }).join(' ');
    if (clean(t)) return cut(t);
  }
  const tag = el.localName;
  if (tag === 'input') {
    const ty = (el.type || '').toLowerCase();
    if (ty === 'submit') return cut(el.value || 'Submit');
    if (ty === 'reset') return cut(el.value || 'Reset');
    if (ty === 'button') return cut(el.value);
    if (ty === 'image') return cut(el.alt || 'Submit');
    return cut(labelsOf(el) || el.placeholder || el.title || el.name);
  }
  if (tag === 'textarea' || tag === 'select') {
    return cut(labelsOf(el) || el.placeholder || el.title || el.name);
  }
  if (tag === 'img') return cut(el.alt || el.title);
  let t = clean(el.innerText || el.textContent);
  if (!t) {
    const icon = el.querySelector('img[alt],[aria-label]');
    if (icon) t = clean(icon.getAttribute('alt') || icon.getAttribute('aria-label'));
  }
  return cut(t || el.title);
}
function kindOf(el) { return el.getAttribute('role') || el.localName; }
function editable(el) {
  if (!el || el.disabled || el.readOnly) return false;
  if (el.localName === 'textarea') return true;
  if (el.localName === 'input') return TEXTY.includes((el.type || '').toLowerCase());
  return !!el.isContentEditable;
}
function dialogText(el) {
  const d = el.closest('[role=dialog],[role=alertdialog],dialog,[aria-modal="true"]');
  return d ? clean(d.innerText).slice(0, 400) : '';
}
function describe(el) {
  return {label: nameOf(el), kind: kindOf(el), editable: editable(el),
          password: el.localName === 'input' && (el.type || '').toLowerCase() === 'password',
          dialog_text: dialogText(el), disabled: !!el.disabled};
}
"""


def _script(body: str, **values) -> str:
    """A script: the prelude, then ``body`` with ``__NAME__`` replaced by the
    JSON of each value (JSON is valid JavaScript, so nothing is spliced in as
    code)."""
    for name, value in values.items():
        body = body.replace(f"__{name.upper()}__", json.dumps(value))
    return "(() => {" + _PRELUDE + body + "})()"


_FIND = r"""
const q = clean(__QUERY__).toLowerCase();
const seen = new Set(), out = [];
const add = el => { if (el && !seen.has(el) && visible(el)) { seen.add(el); out.push(el); } };
document.querySelectorAll(CLICKABLE).forEach(el => {
  if (nameOf(el).toLowerCase().includes(q)) add(el);
});
document.querySelectorAll('[aria-label],img[alt]').forEach(el => {
  if (nameOf(el).toLowerCase().includes(q)) add(el.closest(CLICKABLE) || el);
});
if (document.body) {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const parent = node.parentElement;
    if (!parent || parent.closest('script,style,noscript,template')) continue;
    if (clean(node.nodeValue).toLowerCase().includes(q)) add(parent.closest(CLICKABLE) || parent);
  }
}
out.sort((a, b) => a === b ? 0
  : (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
const kept = out.slice(0, __LIMIT__);
S.matches = kept;
return {total: out.length, matches: kept.map((el, i) => ({
  n: i + 1, label: nameOf(el), kind: kindOf(el),
  clickable: el.matches(CLICKABLE), editable: editable(el)}))};
"""

# The page map for bank_snapshot (#1079, owner's choice 2, comment 14666):
# every visible element a student can press or type into, in the top
# document, numbered. Elements in view come first when the list must be cut,
# and the kept ones are listed in page order. A ref ("s<map>-<n>") is good
# only for the latest map of this document: a new map, a new page or the
# element leaving the page makes it stale.
_SNAPSHOT = r"""
S.snap = (S.snap || 0) + 1;
const all = Array.from(document.querySelectorAll(CLICKABLE)).filter(visible);
const inView = el => {
  const r = el.getBoundingClientRect();
  return r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
};
const order = new Map(all.map((e, i) => [e, i]));
const kept = all.filter(inView).concat(all.filter(e => !inView(e))).slice(0, __LIMIT__);
kept.sort((a, b) => order.get(a) - order.get(b));
S.refs = {snap: S.snap, list: kept};
const kind = el => {
  if (el.getAttribute('role')) return el.getAttribute('role');
  if (el.localName === 'input') return 'input:' + ((el.type || 'text').toLowerCase());
  return el.localName;
};
return {snap: S.snap, total: all.length, items: kept.map((el, i) => {
  const d = {ref: 's' + S.snap + '-' + (i + 1), kind: kind(el), name: nameOf(el).slice(0, 80),
             in_view: inView(el)};
  if (editable(el)) d.editable = true;
  if (el.disabled) d.disabled = true;
  const ty = (el.type || '').toLowerCase();
  if (ty === 'checkbox' || ty === 'radio') d.checked = !!el.checked;
  else if (el.hasAttribute('aria-checked')) d.checked = el.getAttribute('aria-checked') === 'true';
  return d;
})};
"""

_RESOLVE = r"""
const spec = __SPEC__;
let el = null, count = 1;
if (spec.ref != null) {
  const m = /^s(\d+)-(\d+)$/.exec(String(spec.ref).trim());
  if (!m) return {error: 'bad_ref'};
  if (!S.refs || Number(m[1]) !== S.refs.snap) return {error: 'stale_ref'};
  el = S.refs.list[Number(m[2]) - 1] || null;
  if (!el) return {error: 'bad_ref'};
  if (!el.isConnected) return {error: 'stale_ref'};
} else if (spec.match != null) {
  el = S.matches[spec.match - 1] || null;
  if (!el) return {error: 'no_match'};
  if (!el.isConnected) return {error: 'gone'};
} else if (spec.selector) {
  let all;
  try { all = Array.from(document.querySelectorAll(spec.selector)).filter(visible); }
  catch (e) { return {error: 'bad_selector'}; }
  count = all.length; el = all[0] || null;
  if (!el) return {error: 'not_found'};
} else {
  const q = clean(spec.label).toLowerCase();
  const all = Array.from(document.querySelectorAll(CLICKABLE)).filter(visible);
  let hits = all.filter(e => nameOf(e).toLowerCase() === q);
  if (!hits.length) hits = all.filter(e => nameOf(e).toLowerCase().includes(q));
  count = hits.length; el = hits[0] || null;
  if (!el) return {error: 'not_found'};
}
if (!visible(el)) return {error: 'hidden'};
S.target = el;
return Object.assign(describe(el), {count: count});
"""

_INTO_VIEW = r"""
const el = S.target;
if (!el || !el.isConnected) return {error: 'gone'};
el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
return {ok: true};
"""

# #1096: a site's menu drawer puts a transparent full-viewport click-away
# backdrop over the page, so every target reads as covered. When the element
# on top is (inside) such a layer, the answer carries ``backdrop``: where WIMI
# may click once to close it, and its own name. See _BACKDROP_SHARE.
_BACKDROP = r"""
const MODALS = 'dialog,[role=dialog][aria-modal="true"],[role=alertdialog][aria-modal="true"]';
function modalOpen() {
  return Array.from(document.querySelectorAll(MODALS)).some(d =>
    d.localName === 'dialog' ? d.matches(':modal') : visible(d));
}
function ownName(n) {
  const aria = clean(n.getAttribute('aria-label'));
  if (aria) return aria.slice(0, 160);
  if (n.getAttribute('aria-labelledby')) return nameOf(n);
  if (!n.children.length) return nameOf(n);
  return clean(n.title).slice(0, 160);
}
function layerOver(hit, el) {
  const area = innerWidth * innerHeight;
  if (!area) return null;
  for (let n = hit; n && n !== document.body && n !== document.documentElement;
       n = n.parentElement) {
    if (n.contains(el)) return null;
    const pos = getComputedStyle(n).position;
    if (pos !== 'fixed' && pos !== 'sticky' && pos !== 'absolute') continue;
    const r = n.getBoundingClientRect();
    const w = Math.max(0, Math.min(innerWidth, r.right) - Math.max(0, r.left));
    const h = Math.max(0, Math.min(innerHeight, r.bottom) - Math.max(0, r.top));
    if (w * h >= __SHARE__ * area) return n;
  }
  return null;
}
const PRESSABLE = 'a[href],input,select,textarea,summary,[role=link],[role=menuitem],'
  + '[role=option],[role=tab],[role=checkbox],[role=radio],[role=switch],button,[role=button]';
function onLayer(layer, x, y) {
  const p = document.elementFromPoint(x, y);
  if (!p || !layer.contains(p) || p.closest('a[href]')) return false;
  // A control inside the layer (the menu's own items) is not the backdrop;
  // the layer itself being a button (a "Close menu" backdrop) is.
  const c = p.closest(PRESSABLE);
  return !c || c.contains(layer);
}
function backdropAt(hit, el) {
  if (modalOpen()) return null;
  const layer = layerOver(hit, el);
  if (!layer) return null;
  const cols = 16, rows = 12, good = [], other = [];
  for (let i = 0; i < cols; i++) for (let j = 0; j < rows; j++) {
    const x = (i + 0.5) * innerWidth / cols, y = (j + 0.5) * innerHeight / rows;
    (onLayer(layer, x, y) ? good : other).push([x, y]);
  }
  if (!good.length) return {label: ownName(layer), x: null, y: null};
  let best = good[0], far = -1;
  good.forEach(([x, y]) => {
    const d = other.length
      ? Math.min(...other.map(([a, b]) => Math.hypot(a - x, b - y)))
      : Math.hypot(x - innerWidth / 2, y - innerHeight / 2);
    if (d > far) { far = d; best = [x, y]; }
  });
  return {label: ownName(layer), x: best[0], y: best[1]};
}
"""

_POINT = r"""
const el = S.target, expect = __EXPECT__;
if (!el || !el.isConnected) return {error: 'gone'};
if (expect !== null && nameOf(el) !== expect) return {error: 'changed', label: nameOf(el)};
const rects = Array.from(el.getClientRects()).filter(r => r.width > 0 && r.height > 0);
if (!rects.length) return {error: 'hidden'};
const r = rects[0];
const x = Math.max(0, Math.min(innerWidth - 1, r.left + r.width / 2));
const y = Math.max(0, Math.min(innerHeight - 1, r.top + r.height / 2));
const hit = document.elementFromPoint(x, y);
if (!hit) return {error: 'offscreen'};
if (hit !== el && !el.contains(hit)) {
  if (hit.localName === 'iframe') return {error: 'frame'};
  const viaLabel = el.labels && Array.from(el.labels).some(l => l.contains(hit));
  if (!viaLabel) {
    const out = {error: 'covered', by: nameOf(hit)};
    const bd = backdropAt(hit, el);
    if (bd) out.backdrop = bd;
    return out;
  }
}
return {x: x, y: y};
"""

_ACTIVE = r"""
const a = document.activeElement;
if (!a || a === document.body || a === document.documentElement) {
  return {label: '', kind: 'page', editable: false, password: false, dialog_text: '',
          form_submit_label: ''};
}
if (a.localName === 'iframe') return {error: 'frame'};
const d = describe(a);
let submit = '';
if (a.form) {
  const b = a.form.querySelector('button:not([type]),button[type=submit],input[type=submit],input[type=image]');
  if (b) submit = nameOf(b) || 'Submit';
}
d.form_submit_label = submit;
return d;
"""

_FOCUS_TARGET = r"""
const el = S.target;
if (!el || !el.isConnected) return {error: 'gone'};
const was = document.activeElement === el;
if (!was && editable(el)) el.focus();
return {focused: document.activeElement === el, by_click: was};
"""

_SCROLL = r"""
const spec = __SPEC__;
function scroller(el) {
  for (let n = el; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
    const st = getComputedStyle(n);
    if (/(auto|scroll|overlay)/.test(st.overflowY) && n.scrollHeight > n.clientHeight + 1) return n;
  }
  return document.scrollingElement || document.documentElement;
}
const at = document.elementFromPoint(innerWidth / 2, innerHeight / 2) || document.body;
const box = scroller(at);
const page = box === document.scrollingElement || box === document.documentElement;
const view = page ? innerHeight : box.clientHeight;
const before = box.scrollTop;
if (spec.where === 'top') box.scrollTop = 0;
else if (spec.where === 'bottom') box.scrollTop = box.scrollHeight;
else box.scrollBy({top: Math.round(spec.pages * view * 0.9) * (spec.where === 'up' ? -1 : 1),
                   behavior: 'instant'});
const after = box.scrollTop;
return {moved: Math.round(after - before), at_top: after <= 0,
        at_bottom: after + (page ? innerHeight : box.clientHeight) >= box.scrollHeight - 1,
        container: page ? 'page' : (nameOf(box).slice(0, 40) || box.localName)};
"""

# The highlight drawn round a target just before a click or typing, when the
# pane is on screen (#1079 follow-up, owner's choice of visuals). A host
# element with every property set inline and !important (an author rule,
# !important or not, cannot beat that), holding a CLOSED shadow root the
# page cannot open, so the page can neither style the outline nor read it.
# pointer-events: none, so it is never what a click lands on; and it is
# removed before the click point is measured again. The colours are fixed,
# not WIMI's theme tokens: the page is the bank's document, where WIMI's
# stylesheet and its custom properties do not exist.
_HIGHLIGHT = r"""
const el = __WHICH__ === 'active' ? document.activeElement : S.target;
if (S.highlight && S.highlight.isConnected) S.highlight.remove();
S.highlight = null;
if (!el || !el.isConnected || el === document.body) return {drawn: false};
const r = el.getBoundingClientRect();
const host = document.createElement('wimi-highlight');
host.setAttribute('aria-hidden', 'true');
const px = v => Math.round(v) + 'px !important;';
host.style.cssText = 'all: initial !important; display: block !important;'
  + ' position: fixed !important; pointer-events: none !important;'
  + ' z-index: 2147483647 !important; margin: 0 !important;'
  + ' left: ' + px(r.left - 4) + ' top: ' + px(r.top - 4)
  + ' width: ' + px(r.width + 8) + ' height: ' + px(r.height + 8);
const root = host.attachShadow({mode: 'closed'});
const ring = document.createElement('div');
ring.style.cssText = 'box-sizing: border-box; width: 100%; height: 100%;'
  + ' border: 3px solid #1d4ed8; border-radius: 6px;'
  + ' box-shadow: 0 0 0 2px #ffffff, inset 0 0 0 1px #ffffff;';
root.appendChild(ring);
document.documentElement.appendChild(host);
S.highlight = host;
return {drawn: true};
"""

_UNHIGHLIGHT = r"""
if (S.highlight && S.highlight.isConnected) S.highlight.remove();
S.highlight = null;
return {ok: true};
"""

#: How long the highlight shows before the click or the typing.
HIGHLIGHT_MS = 600

# #1221: did the click reach its target? Listeners in this (application)
# world, capturing on window, so they run before any of the page's handlers
# below window and see what the press really landed on. Armed just before
# the click is sent and read (and removed) once it has settled. A press on
# the target, inside it, or on a label of it counts, as in _POINT.
_ARM_CLICK = r"""
if (S.click) S.click.off();
const el = S.target;
const seen = {any: 0, hit: 0, at: ''};
const types = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
const on = e => {
  if (!e.isTrusted) return;
  seen.any += 1;
  const t = e.target;
  const onEl = !!el && t instanceof Node && (t === el || el.contains(t)
    || (el.labels && Array.from(el.labels).some(l => l.contains(t))));
  if (onEl) seen.hit += 1;
  else if (!seen.at) seen.at = t && t.nodeType === 1 ? nameOf(t) || t.localName : '';
};
types.forEach(t => window.addEventListener(t, on, true));
S.click = {seen: seen, off: () => types.forEach(t => window.removeEventListener(t, on, true))};
return {ok: true};
"""

_CLICK_LANDED = r"""
const c = S.click;
if (!c) return {armed: false};
if (__FINAL__ || c.seen.hit) { c.off(); S.click = null; }
return {armed: true, any: c.seen.any, hit: c.seen.hit, at: c.seen.at};
"""

_DISARM_CLICK = r"""
if (S.click) { S.click.off(); S.click = null; }
return {ok: true};
"""

#: Why a script said no, as the sentence the model gets.
_REASONS = {
    'no_match': ("There is no such match. Use bank_find first; its matches are "
                 "numbered from 1."),
    'gone': ("The page changed since that was found, so it is no longer there. "
             "Use bank_find again."),
    'bad_selector': "That CSS selector is not valid.",
    'stale_ref': ("That ref is from an earlier map of the page, or the page has "
                  "changed since. Map the page again with bank_snapshot and use "
                  "the new refs."),
    'bad_ref': ("There is no such ref. Refs look like s2-14 and come from the "
                "latest bank_snapshot."),
    # A weak model repeated bank_find for 40 steps after this (machine B,
    # 2026-11-21), so the sentence names the way out.
    'not_found': ("Nothing on the page matches that. Before trying other "
                  "words, read the page with read_bank_page to see what it "
                  "actually says, or stop and ask the student."),
    'hidden': "That element is on the page but not shown, so it cannot be pressed.",
    'offscreen': "That element could not be brought into view.",
    'frame': ("That is inside a frame of the page, which the assistant cannot "
              "reach. Ask the student to do it."),
    'covered': "Something else is on top of that element, so the click would land there.",
    # #1096: a menu's click-away backdrop WIMI could not get past (it clicked
    # it once and it stayed, or it may not click it).
    'backdrop': ("A menu's backdrop covers the page, so the click would land on "
                 "it. Click outside the menu or pick an item in it."),
    'backdrop_stays': ("A menu's backdrop covers the page, and it was still there "
                       "after WIMI clicked it once to close the menu, so WIMI did "
                       "not click that element. Click outside the menu or pick an "
                       "item in it."),
    'backdrop_changed_page': ("WIMI clicked a menu's backdrop to close it, and "
                              "the page changed, so it did not click that "
                              "element. Read the page with read_bank_page "
                              "before you go on."),
    'changed': "The element's text changed before the click, so WIMI did not click it.",
    # #1221: a click sent but not received by its target. Nothing reached
    # the target, so trying again cannot press it twice.
    'not_delivered': ("The click did not reach the page, so nothing was pressed. "
                      "Try the click again."),
    'missed': ("The click landed on something else on the page, not on that "
               "element, so that element was not pressed. Map the page again "
               "with bank_snapshot before you try again."),
    'not_confirmed': ("WIMI could not tell whether the click reached the page. "
                      "Read the page with read_bank_page before you try again."),
}


def _refusal(code: str, message: str, **extra) -> Dict[str, Any]:
    return {"ok": False, "code": code, "message": message, **extra}


class PaneControl:
    """One action at a time, on the GUI thread, for the pane's controller."""

    def __init__(self, controller):
        self._c = controller
        #: The action under way: (token, answer, cleanup), or None.
        self._current = None
        self._tokens = 0

    # -- what the driver calls ------------------------------------------------

    def run(self, action: str, args: Dict[str, Any], answer: Answer) -> None:
        handler = getattr(self, "_do_" + action, None)
        if handler is None:
            answer(_refusal("unknown_action", "WIMI has no such pane action."))
            return
        refused = self._page_check(allow_blank=action == "navigate")
        if refused is not None:
            answer(refused)
            return
        if self._current is not None:
            # A late answer from an action whose tool stopped waiting.
            self._end(self._current[0], _refusal("superseded", "Another action started."))
        self._tokens += 1
        token = self._tokens
        self._current = (token, answer, [])

        def start():
            try:
                handler(token, args or {})
            except Exception:  # noqa: BLE001 - the tool must always get an answer
                self._end(token, _refusal("pane_failed",
                                          "The question bank pane could not do that. "
                                          "WIMI's log may say why."))
        if self._wake(token):
            self._when_visible(token, start)
        else:
            start()

    def _when_visible(self, token: int, then: Callable[[], None], waited: int = 0) -> None:
        """After waking a hidden page: wait until it reports itself visible
        (polled, up to :data:`WAKE_LIMIT_MS`), then :data:`WAKE_MS` more for
        the frame a click is hit-tested against. A fixed wait alone was too
        short on a loaded machine (one ``bank_type`` in a full test run lost
        the click that gives the field its focus)."""
        def got(state):
            if state == "visible" or waited >= WAKE_LIMIT_MS:
                self._after(token, WAKE_MS, then)
            else:
                self._after(token, 50, lambda: self._when_visible(token, then, waited + 50))
        self._js(token, "document.visibilityState", got)

    def _wake(self, token: int) -> bool:
        """Make a hidden pane's page visible for the length of one action.

        Measured offscreen on Qt 6.11.2: a page that LOADED while its view
        was hidden takes no mouse input at all (Chromium has drawn no frame
        to hit-test against, so a click and the focus it would give are
        lost), while ``QWebEnginePage.setVisible(True)`` makes the same
        click land and arrive trusted. The pane is hidden whenever the
        assistant panel has the shared slot, so this is the normal case. The
        page is put back to hidden when the action ends, unless the student
        has shown the pane meanwhile. ``True`` when the page was woken (the
        caller waits :data:`WAKE_MS` for a frame)."""
        view = self._view()
        page = view.page()
        # #1221: a view never on screen this run has a 0x0 viewport, which
        # setVisible alone does not change; give it its on-screen size.
        if not view.isVisible():
            self._c.lay_out_hidden_view(view)
        if view.isVisible() or page.isVisible():
            return False
        page.setVisible(True)

        def restore():
            if not view.isVisible():
                page.setVisible(False)
        self._current[2].append(restore)
        return True

    def abort(self, code: str = "stopped", message: str = STOPPED_MESSAGE) -> None:
        """The panel's Stop: end the action under way, now. The student
        touching the pane during a run ends it the same way, with
        ``code='touched'`` and :data:`TOUCHED_MESSAGE` (#1102 Wave 2)."""
        current = self._current
        if current is not None:
            view = self._view()
            if view is not None and current[2] and "loading" in current[2]:
                view.stop()
            self._end(current[0], _refusal(code, message))

    # -- plumbing -----------------------------------------------------------------

    def _view(self):
        return self._c._view

    def _live(self, token: int) -> bool:
        return self._current is not None and self._current[0] == token

    def _end(self, token: int, result: Dict[str, Any]) -> None:
        if not self._live(token):
            return
        _token, answer, flags = self._current
        self._current = None
        for item in flags:
            if callable(item):  # a signal connection the action made
                try:
                    item()
                except (TypeError, RuntimeError):
                    pass
        answer(result)

    def _page_check(self, allow_blank: bool = False) -> Optional[Dict[str, Any]]:
        view = self._view()
        if view is None:
            return _refusal("pane_not_available", "This WIMI has no question bank pane.")
        if not self._c._has_loaded_page():
            if allow_blank:
                return None
            return _refusal(
                "pane_blank",
                "The question bank pane has no page open. Use bank_navigate to "
                "open one, or ask the student to open the question bank (View, "
                "then Question bank, or Ctrl+B).")
        url = view.url()
        if self._c._is_local_view(view) or url.isLocalFile() or url.scheme().lower() == "file":
            return _refusal(
                "local_file",
                "The tab in front of the question bank pane is a file from this "
                "computer, and the assistant does not act on local files. Ask the "
                "student to switch to the question bank's own tab.")
        if url.scheme().lower() not in ("http", "https") and not allow_blank:
            return _refusal(
                "not_a_web_page",
                "The question bank pane is not showing a web page the assistant "
                "can use. Use bank_navigate to open one.")
        return None

    def _js(self, token: int, script: str, then: Callable[[Any], None]) -> None:
        view = self._view()

        def got(result):
            if self._live(token):
                then(result)
        view.page().runJavaScript(script, _APP, got)

    def _after(self, token: int, ms: int, then: Callable[[], None]) -> None:
        QTimer.singleShot(ms, lambda: then() if self._live(token) else None)

    def _state(self) -> Dict[str, Any]:
        view = self._view()
        url = view.url().toString() if view is not None else ""
        return {"host": host_of(url), "title": (view.title() if view else "") or ""}

    def _script_error(self, token: int, result, backdrop_tried: bool = False) -> bool:
        """End with a refusal if a script answered ``{error}``; True if it did.
        ``backdrop_tried``: WIMI has already clicked a backdrop once in this
        action (#1096), so a backdrop still there is named as such."""
        if not isinstance(result, dict):
            self._end(token, _refusal("page_unreadable",
                                      "The page did not answer; it may still be "
                                      "loading. Try again in a moment."))
            return True
        code = result.get("error")
        if code:
            message = _REASONS.get(code, "The page refused that.")
            backdrop = result.get("backdrop") if code == "covered" else None
            if isinstance(backdrop, dict):
                # #1096: name the backdrop rather than "something else".
                message = _REASONS["backdrop_stays" if backdrop_tried else "backdrop"]
                if backdrop.get("label"):
                    message += f" (The backdrop is “{str(backdrop['label'])[:60]}”.)"
            elif code == "covered" and result.get("by"):
                message += f" (It is covered by “{result['by'][:60]}”.)"
            self._end(token, _refusal(code, message))
            return True
        return False

    # -- navigation ---------------------------------------------------------------

    def _wait_for_load(self, token: int, extra: Dict[str, Any]) -> None:
        view = self._view()
        self._current[2].append("loading")

        def finished(ok):
            self._end(token, {"ok": True, "loaded": bool(ok), **extra, **self._state()})

        view.loadFinished.connect(finished)
        self._current[2].append(lambda: view.loadFinished.disconnect(finished))

        def too_long():
            self._end(token, {"ok": True, "loaded": False, "still_loading": True,
                              **extra, **self._state()})
        self._after(token, LOAD_WAIT_MS, too_long)

    def _do_navigate(self, token: int, args: Dict[str, Any]) -> None:
        url = str(args.get("url") or "")
        if QUrl(url).scheme().lower() not in ("http", "https"):
            # The tool checked already; this is the second lock on the door.
            self._end(token, _refusal("not_a_web_address",
                                      "The assistant opens only http and https addresses."))
            return
        self._wait_for_load(token, {"action": "navigate"})
        self._c._load(url)

    def _do_back(self, token: int, args: Dict[str, Any]) -> None:
        view = self._view()
        if not view.history().canGoBack():
            self._end(token, _refusal("no_history",
                                      "There is no earlier page in this tab to go back to."))
            return
        self._wait_for_load(token, {"action": "back"})
        view.back()

    def _do_reload(self, token: int, args: Dict[str, Any]) -> None:
        self._wait_for_load(token, {"action": "reload"})
        self._view().reload()

    # -- reading the page's shape ---------------------------------------------------

    def _do_find(self, token: int, args: Dict[str, Any]) -> None:
        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "find", "total": result.get("total", 0),
                              "matches": result.get("matches") or [], **self._state()})
        self._js(token, _script(_FIND, query=str(args.get("text") or ""),
                                limit=int(args.get("limit") or 25)), got)

    def _do_scroll(self, token: int, args: Dict[str, Any]) -> None:
        if args.get("target"):
            def into_view(result):
                if self._script_error(token, result):
                    return
                self._js(token, _script(_INTO_VIEW), done_target)

            def done_target(result):
                if self._script_error(token, result):
                    return
                self._end(token, {"ok": True, "action": "scroll", "scrolled_to": True,
                                  **self._state()})
            self._js(token, _script(_RESOLVE, spec=args["target"]), into_view)
            return

        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "scroll", **result, **self._state()})
        self._js(token, _script(_SCROLL, spec={"where": args.get("where") or "down",
                                               "pages": float(args.get("pages") or 1)}), got)

    def _do_snapshot(self, token: int, args: Dict[str, Any]) -> None:
        """The numbered map of what can be pressed or typed into (#1079)."""
        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "snapshot", **result, **self._state()})
        self._js(token, _script(_SNAPSHOT, limit=int(args.get("limit") or 150)), got)

    def _do_resolve(self, token: int, args: Dict[str, Any]) -> None:
        """Find the element a click or typing is aimed at, and say what it is,
        so the tool can decide whether to ask the student. Clicks nothing."""
        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "resolve", **result, **self._state()})
        self._js(token, _script(_RESOLVE, spec=args.get("target") or {}), got)

    def _do_focus_target(self, token: int, args: Dict[str, Any]) -> None:
        """After clicking a field to type into it: if the click did not give
        it the focus (a page that moved it elsewhere, a slow machine), give
        the field the focus itself. Typing still goes in as real key events."""
        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "focus_target", **result})
        self._js(token, _script(_FOCUS_TARGET), got)

    def _do_active(self, token: int, args: Dict[str, Any]) -> None:
        """What has the keyboard focus, for typing and for a key that might
        press a button."""
        def got(result):
            if self._script_error(token, result):
                return
            self._end(token, {"ok": True, "action": "active", **result, **self._state()})
        self._js(token, _script(_ACTIVE), got)

    # -- input --------------------------------------------------------------------

    def _target_widget(self):
        view = self._view()
        return view.focusProxy() or view

    def _do_click(self, token: int, args: Dict[str, Any]) -> None:
        """Click the element :meth:`_do_resolve` chose, as a mouse would:
        scroll it into view, measure it again, check nothing covers its
        centre, then a real move, press and release there.

        #1096 (owner, comment 16654, "Click the backdrop once"): when what
        covers the target is a menu's click-away backdrop (see
        :data:`BACKDROP_SHARE` and ``_BACKDROP``; never while a modal dialog
        is open), WIMI first clicks the backdrop once, at a point on it away
        from the menu, waits for it to go, and then measures and clicks the
        target exactly as before. At most once an action; a backdrop still
        there after it is refused as ``covered``, naming the backdrop. A
        backdrop whose own name looks irreversible is not clicked unless the
        student allowed it (``backdrop_allowed``, the tool asks first). The
        answer carries ``closed_backdrop`` so the conversation can say so."""
        expect = args.get("expect_label")

        def point_script():
            return _script(_BACKDROP + _POINT, expect=expect, share=BACKDROP_SHARE)
        closed = {"done": False, "label": ""}

        def scrolled(result):
            if self._script_error(token, result, closed["done"]):
                return
            self._after(token, SCROLL_SETTLE_MS, measure)

        def measure():
            self._js(token, point_script(), first_point)

        def first_point(result):
            # Checked once before the highlight, so a covered or changed
            # target is refused without one; and measured AGAIN after it,
            # with the highlight gone, so the click point and the label
            # check are those of the moment of the click.
            if (isinstance(result, dict) and result.get("error") == "covered"
                    and isinstance(result.get("backdrop"), dict) and not closed["done"]):
                dismiss(result["backdrop"])
                return
            if self._script_error(token, result, closed["done"]):
                return
            if not self._on_screen():
                press(result)
                return
            self._highlight(token, "target", lambda: self._js(
                token, point_script(), press))

        def dismiss(backdrop):
            label = str(backdrop.get("label") or "")
            if backdrop.get("x") is None or backdrop.get("y") is None:
                self._script_error(token, {"error": "covered", "backdrop": backdrop})
                return
            if looks_irreversible(label) and args.get("backdrop_allowed") != label:
                self._end(token, _refusal(
                    "backdrop_needs_allow",
                    "A menu's backdrop covers the page, and its name looks like "
                    "a button that cannot be undone, so WIMI asks before "
                    "clicking it.", backdrop_label=label[:160]))
                return
            closed.update(done=True, label=label)
            view = self._view()
            before = view.url().toString()
            started = []

            def on_started():
                started.append(True)
            view.loadStarted.connect(on_started)

            def disconnect():
                try:
                    view.loadStarted.disconnect(on_started)
                except (TypeError, RuntimeError):
                    pass
            self._current[2].append(disconnect)
            zoom = view.zoomFactor() or 1.0
            where = QPointF(float(backdrop["x"]) * zoom, float(backdrop["y"]) * zoom)
            wait = FRAME_SETTLE_MS if self._draw_hidden_frame() else 0

            def send():
                self._send_click(where)
                self._after(token, BACKDROP_SETTLE_MS, lambda: look(BACKDROP_SETTLE_MS))

            def look(waited):
                def got(result):
                    if started or view.url().toString() != before or (
                            isinstance(result, dict) and result.get("error") == "gone"):
                        disconnect()
                        self._end(token, _refusal("backdrop_changed_page",
                                                  _REASONS["backdrop_changed_page"]))
                        return
                    still = (isinstance(result, dict) and result.get("error") == "covered"
                             and isinstance(result.get("backdrop"), dict))
                    if still and waited < BACKDROP_WAIT_MS:
                        self._after(token, 100, lambda: look(waited + 100))
                        return
                    disconnect()
                    if still:
                        self._script_error(token, result, True)
                        return
                    # Gone: the target is measured and clicked as any other.
                    self._js(token, _script(_INTO_VIEW), scrolled)
                self._js(token, point_script(), got)
            self._after(token, wait, send)

        def press(result):
            if self._script_error(token, result, closed["done"]):
                return
            view = self._view()
            zoom = view.zoomFactor() or 1.0
            point = QPointF(float(result["x"]) * zoom, float(result["y"]) * zoom)
            page = view.page()
            # Stop, or any other end, takes the listeners away too.
            self._current[2].append(
                lambda: page.runJavaScript(_script(_DISARM_CLICK), _APP))
            wait = FRAME_SETTLE_MS if self._draw_hidden_frame() else 0
            extra = ({"closed_backdrop": True, "backdrop_label": closed["label"][:80]}
                     if closed["done"] else {})

            def send():
                self._settle_after_input(
                    token, "click", lambda: self._send_click(point),
                    landed=lambda final, then: self._js(
                        token, _script(_CLICK_LANDED, final=final), then),
                    ok_extra=extra)
            self._js(token, _script(_ARM_CLICK), lambda _r: self._after(token, wait, send))

        self._js(token, _script(_INTO_VIEW), scrolled)

    def _draw_hidden_frame(self) -> bool:
        """Draw one frame of a hidden pane's page just before a click (#1221).

        A hidden pane's ``QQuickWidget`` draws no frames (its page runs no
        ``requestAnimationFrame`` at all, measured), and a click sent with
        no frame drawn since the page was woken is lost inside Chromium:
        Qt delivers the press and release to the view exactly as for a
        click that lands, and the page sees nothing. Measured on Linux
        offscreen with eight busy CPU loops, the #1221 never-shown flow,
        interleaved runs: 27 of 30 clicks lost without this frame, 0 of 30
        with it; idle, about 1 in 20 lost. ``True`` when it drew one."""
        view = self._view()
        if view is None or view.isVisible():
            return False
        inner = view.focusProxy()
        if inner is None or not view.isAncestorOf(inner):
            return False
        self._c._render_once(view, inner)
        return True

    def _on_screen(self) -> bool:
        """Whether the student can see the pane (it is hidden whenever the
        assistant panel has the shared slot)."""
        view = self._view()
        return bool(view is not None and view.isVisible())

    def _highlight(self, token: int, which: str, then: Callable[[], None]) -> None:
        """Outline the target (or what has the focus) for
        :data:`HIGHLIGHT_MS`, take the outline away, then ``then()``."""
        unhighlight = _script(_UNHIGHLIGHT)
        view = self._view()
        # Ending the action any other way (Stop) takes the outline away too.
        self._current[2].append(
            lambda: view.page().runJavaScript(unhighlight, _APP))

        def drawn(_result):
            self._after(token, HIGHLIGHT_MS, lambda: self._js(
                token, unhighlight, lambda _r: then()))
        self._js(token, _script(_HIGHLIGHT, which=which), drawn)

    def _send_click(self, point: QPointF) -> None:
        target = self._target_widget()
        left = Qt.MouseButton.LeftButton
        none = Qt.MouseButton.NoButton
        mods = Qt.KeyboardModifier.NoModifier
        for kind, button, buttons in (
            (QEvent.Type.MouseMove, none, none),
            (QEvent.Type.MouseButtonPress, left, left),
            (QEvent.Type.MouseButtonRelease, left, none),
        ):
            with synthetic_input():
                QApplication.sendEvent(target, QMouseEvent(kind, point, point, button, buttons, mods))

    def _key(self, key: int, text: str = "",
             mods=Qt.KeyboardModifier.NoModifier) -> None:
        target = self._target_widget()
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            with synthetic_input():
                QApplication.sendEvent(target, QKeyEvent(kind, key, mods, text))

    def _do_type(self, token: int, args: Dict[str, Any]) -> None:
        """Type ``text`` into what has the focus, one key event a character,
        a chunk per event-loop turn so Stop lands between characters."""
        text = str(args.get("text") or "")
        if args.get("highlight", True) and self._on_screen() and not args.get("_highlighted"):
            # The field typing goes into, outlined first when the pane is on
            # screen (a field the tool clicked into was outlined by the click).
            self._highlight(token, "active", lambda: self._do_type(
                token, dict(args, _highlighted=True)))
            return
        if args.get("clear"):
            self._key(Qt.Key.Key_A, "a", Qt.KeyboardModifier.ControlModifier)
            self._key(Qt.Key.Key_Backspace)
        position = [0]

        def chunk():
            end = min(len(text), position[0] + TYPE_CHUNK)
            for ch in text[position[0]:end]:
                code = ord(ch.upper()) if ord(ch) < 0x7f else 0
                self._key(code, ch)
            position[0] = end
            if end < len(text):
                self._after(token, 15, chunk)
            else:
                self._after(token, 100, lambda: self._end(token, {
                    "ok": True, "action": "type", "typed_chars": len(text),
                    **self._state()}))
        chunk()

    def _do_press_key(self, token: int, args: Dict[str, Any]) -> None:
        name = KEYS.get(str(args.get("key") or ""))
        if name is None:
            self._end(token, _refusal("key_not_allowed", "That key is not one WIMI presses."))
            return
        text = {"Return": "\r", "Tab": "\t", "Space": " ", "Escape": "\x1b"}.get(name, "")
        self._settle_after_input(
            token, "press_key", lambda: self._key(getattr(Qt.Key, "Key_" + name), text))

    def _settle_after_input(self, token: int, action: str, send: Callable[[], None],
                            landed: Optional[Callable[[bool, Callable[[Any], None]], None]] = None,
                            ok_extra: Optional[Dict[str, Any]] = None) -> None:
        """Send the input, then answer after :data:`SETTLE_MS`; if the input
        started a page load that has not finished by then, answer when it
        does (up to :data:`LOAD_WAIT_MS`), so the next action sees the new
        page.

        ``landed`` (a click, #1221): when the page did not navigate, ask it
        what the armed listeners saw, and answer ``ok`` only if a trusted
        press or click reached the target. Machine B saw a click on a pane
        never on screen answer ``ok`` while the button's handler never ran
        (1 run in 8); sending the input proves nothing about receiving it."""
        view = self._view()
        before = view.url().toString()
        seen = {"started": False, "finished": None}
        ok_extra = ok_extra or {}

        def on_started():
            seen["started"] = True
            seen["finished"] = None

        def on_finished(ok):
            seen["finished"] = bool(ok)
            if waiting[0]:
                done()

        waiting = [False]
        view.loadStarted.connect(on_started)
        view.loadFinished.connect(on_finished)

        def disconnect():
            for signal, slot in ((view.loadStarted, on_started),
                                 (view.loadFinished, on_finished)):
                try:
                    signal.disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self._current[2].append(disconnect)

        def done():
            waiting[0] = False
            extra = {"ok": True, "action": action, **ok_extra,
                     "navigated": seen["started"] or view.url().toString() != before}
            if seen["started"]:
                extra["loaded"] = bool(seen["finished"])
            if landed is None or extra["navigated"]:
                self._end(token, {**extra, **self._state()})
                return
            # A page that stops answering scripts must not hold the action.
            self._after(token, LANDED_WAIT_MS + 2000, lambda: None if seen["started"] else
                        self._end(token, _refusal("not_confirmed", _REASONS["not_confirmed"])))
            look(0)

        def look(waited):
            final = waited >= LANDED_WAIT_MS

            def checked(result):
                if seen["started"] or view.url().toString() != before:
                    settle()  # a load or a same-page move began meanwhile
                elif not isinstance(result, dict):
                    if final:
                        self._end(token, _refusal("not_confirmed", _REASONS["not_confirmed"]))
                    else:
                        self._after(token, LANDED_POLL_MS, lambda: look(waited + LANDED_POLL_MS))
                elif not result.get("armed") or result.get("hit"):
                    # Not armed: the document the listeners were in is gone,
                    # so the click did something.
                    self._end(token, {"ok": True, "action": action, "navigated": False,
                                      **ok_extra, **self._state()})
                elif not final:
                    # Input still on its way is waited for before it is
                    # called lost, so a late click is not answered "try again".
                    self._after(token, LANDED_POLL_MS, lambda: look(waited + LANDED_POLL_MS))
                elif result.get("any"):
                    message = _REASONS["missed"]
                    if result.get("at"):
                        message += f" (It landed on “{str(result['at'])[:60]}”.)"
                    self._end(token, _refusal("missed", message))
                else:
                    self._end(token, _refusal("not_delivered", _REASONS["not_delivered"]))
            landed(final, checked)

        def settle():
            if not seen["started"] or seen["finished"] is not None:
                done()
                return
            waiting[0] = True
            self._current[2].append("loading")
            self._after(token, LOAD_WAIT_MS, done)

        send()
        self._after(token, SETTLE_MS, settle)
