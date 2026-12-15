"""The right-hand slot the question bank and the assistant share (#984 Wave 6).

Owner's answer 12 on the plan, recommendation A: the assistant panel is an
ALTERNATIVE to the question-bank pane in the same place, chosen by a
switcher above them, rather than a third splitter column. Measured in the
plan at the 1130x689 reference viewport: a third column leaves the app
about 516 px, under the 640 px breakpoints; sharing the slot keeps it about
678 px. The cost accepted is that the bank and the assistant are not on
screen together.

:class:`SideSlot` is one splitter child holding a small switcher bar and the
pages. Each page keeps showing and hiding ITSELF -- the browser pane's
controller still calls ``show()``/``hide()`` on its own widget and still
reads the splitter's sizes, unchanged -- and the slot follows: it watches
each page's ``ShowToParent``/``HideToParent`` events, closes the other page
through that page's own closer (so the pane saves its split and tells the
app page it closed, as when its own close button is pressed), shows itself
when a page shows, and hides itself when none is left. So the slot is never
visible empty, and two pages are never visible at once.
"""
from __future__ import annotations

from typing import Callable, Dict, Optional

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QSplitter, QToolButton, QVBoxLayout, QWidget,
)

__all__ = ["SideSlot"]


class _Page:
    def __init__(self, name, widget, button, opener, closer):
        self.name, self.widget, self.button = name, widget, button
        self.opener, self.closer = opener, closer


class SideSlot(QWidget):
    """Splitter child holding the switcher and the alternative pages."""

    def __init__(self, splitter: QSplitter, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("wimiSideSlot")
        self._pages: Dict[str, _Page] = {}
        #: Called with the name now showing (or None) after every change;
        #: MainWindow keeps its View menu check marks with it.
        self.changed: Optional[Callable[[Optional[str]], None]] = None
        self._order = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._bar = QWidget(self)
        self._bar.setObjectName("wimiSideSlotBar")
        bar = QHBoxLayout(self._bar)
        bar.setContentsMargins(6, 3, 6, 3)
        bar.setSpacing(4)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        bar.addStretch(1)
        layout.addWidget(self._bar)
        self._layout = layout
        self._bar_layout = bar
        splitter.addWidget(self)
        self.hide()

    # -- building ------------------------------------------------------------

    def add_page(self, name: str, widget: QWidget, label: str,
                 opener: Callable[[], object], closer: Callable[[], object]) -> None:
        button = QToolButton(self._bar)
        button.setText(label)
        button.setCheckable(True)
        button.setAutoRaise(True)
        button.setAccessibleName(f"Show {label}")
        button.clicked.connect(lambda _checked=False, n=name: self._press(n))
        self._group.addButton(button)
        self._bar_layout.insertWidget(len(self._order), button)
        self._layout.addWidget(widget, 1)
        page = _Page(name, widget, button, opener, closer)
        self._pages[name] = page
        self._order.append(name)
        widget.installEventFilter(self)
        if widget.isHidden():
            self._sync()

    # -- what is showing -----------------------------------------------------

    def current(self) -> Optional[str]:
        for name in self._order:
            if not self._pages[name].widget.isHidden():
                return name
        return None

    def page_widget(self, name: str) -> QWidget:
        return self._pages[name].widget

    def _press(self, name: str) -> None:
        if self.current() != name:
            self._pages[name].opener()
        self._sync()

    def _sync(self) -> None:
        current = self.current()
        for name, page in self._pages.items():
            page.button.setChecked(name == current)
        if self.changed is not None:
            self.changed(current)
        if current is None:
            if not self.isHidden():
                self.hide()
        elif self.isHidden():
            self.show()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            shown = next((p for p in self._pages.values() if p.widget is obj), None)
            if shown is not None:
                if kind == QEvent.Type.ShowToParent:
                    for other in self._pages.values():
                        if other is not shown and not other.widget.isHidden():
                            other.closer()
                self._sync()
        return False
