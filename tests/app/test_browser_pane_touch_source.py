"""The assistant's input stays inside its synthetic span (#1102 Wave 2).

The pane's touch watcher tells the student's input from the assistant's by
:func:`app.browser_pane_control.sending_synthetic_input`, a span the control
module opens around its own sends. That only works while every event the
module sends is delivered synchronously inside the span: ``sendEvent``
returns after the filters have run, ``postEvent`` returns at once and the
event is delivered later, with the span closed, as the student's. The
real-Qt test (``test_browser_pane_touch_stop.py``) measures the delivery
and shows the ``postEvent`` mutant pausing a run; this is the cheap guard
that stops either shape coming back without anyone running that file.
"""
from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / 'src' / 'app' / 'browser_pane_control.py'


def _sends_and_spans(source: str):
    """Every ``sendEvent``/``postEvent`` call, each with whether it sits
    inside a ``with synthetic_input():`` block."""
    tree = ast.parse(source)
    found = []

    def walk(node, inside):
        if isinstance(node, ast.With):
            opens = any(
                isinstance(item.context_expr, ast.Call)
                and getattr(item.context_expr.func, 'id', None) == 'synthetic_input'
                for item in node.items)
            inside = inside or opens
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ('sendEvent', 'postEvent', 'sendPostedEvents'):
            found.append((node.func.attr, node.lineno, inside))
        for child in ast.iter_child_nodes(node):
            walk(child, inside)

    walk(tree, False)
    return found


def test_every_send_is_inside_the_span():
    calls = _sends_and_spans(SOURCE.read_text(encoding='utf-8'))
    assert [c for c in calls if c[0] == 'sendEvent'], (
        'the control module sends no events any more; this guard is measuring nothing')
    assert all(inside for _name, _line, inside in calls), calls


def test_nothing_is_posted():
    calls = _sends_and_spans(SOURCE.read_text(encoding='utf-8'))
    assert not [c for c in calls if c[0] != 'sendEvent'], calls


def test_the_reader_sees_a_send_outside_the_span():
    """The control: the same reader on a send with no span says so."""
    bare = 'def f(t, e):\n    QApplication.sendEvent(t, e)\n'
    wrapped = ('def f(t, e):\n    with synthetic_input():\n'
               '        QApplication.sendEvent(t, e)\n')
    posted = 'def f(t, e):\n    with synthetic_input():\n        QApplication.postEvent(t, e)\n'
    assert _sends_and_spans(bare) == [('sendEvent', 2, False)]
    assert _sends_and_spans(wrapped) == [('sendEvent', 3, True)]
    assert _sends_and_spans(posted) == [('postEvent', 3, True)]
