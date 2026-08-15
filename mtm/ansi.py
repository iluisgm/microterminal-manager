"""A small ANSI renderer for log panes.

Not a terminal emulator -- just enough of one that the services' real output
looks the way it does in conmhost.  The captured smoke-test bytes were
``\\x1b[0m\\x1b[0KCHILD-UP\\x1b[0K\\x1b[?25l\\r\\n``, which is exactly the set
handled here: SGR colour, erase-to-end-of-line, cursor show/hide, and the
carriage returns whisper.cpp uses to redraw progress in place.
"""
from __future__ import annotations

import re

from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor, QFont

# Escape sequences: CSI (colour, erase, cursor), OSC (window title), and the
# short two-character forms.  Anything matched but unhandled is dropped rather
# than printed as mojibake.
ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"      # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL/ST
    r"|\x1b[@-Z\\-_]"               # two-character escapes
)

NORMAL = [
    "#6b727d", "#e06c75", "#98c379", "#e5c07b",
    "#61afef", "#c678dd", "#56b6c2", "#c8ccd4",
]
BRIGHT = [
    "#7f8794", "#ff7b86", "#b5e890", "#ffd68a",
    "#7cc5ff", "#e19bf0", "#6fd6e2", "#ffffff",
]
DEFAULT_FG = "#c8ccd4"


class AnsiRenderer:
    """Feeds ANSI-bearing text into a QTextEdit, honouring colour and \\r."""

    def __init__(self, widget):
        self.widget = widget
        self._fmt = QTextCharFormat()
        self._fmt.setForeground(QColor(DEFAULT_FG))
        self._bold = False

    # -- SGR ---------------------------------------------------------------
    def _apply_sgr(self, params: str) -> None:
        codes = [int(p) if p.isdigit() else 0 for p in (params or "0").split(";") if p != ""] or [0]
        for code in codes:
            if code == 0:
                self._fmt = QTextCharFormat()
                self._fmt.setForeground(QColor(DEFAULT_FG))
                self._bold = False
            elif code == 1:
                self._bold = True
                self._fmt.setFontWeight(QFont.Bold)
            elif code == 22:
                self._bold = False
                self._fmt.setFontWeight(QFont.Normal)
            elif 30 <= code <= 37:
                palette = BRIGHT if self._bold else NORMAL
                self._fmt.setForeground(QColor(palette[code - 30]))
            elif code == 39:
                self._fmt.setForeground(QColor(DEFAULT_FG))
            elif 90 <= code <= 97:
                self._fmt.setForeground(QColor(BRIGHT[code - 90]))
            elif 40 <= code <= 47:
                self._fmt.setBackground(QColor(NORMAL[code - 40]))
            elif code == 49:
                self._fmt.clearBackground()

    # -- cursor-aware insertion -------------------------------------------
    def _cursor(self) -> QTextCursor:
        cursor = self.widget.textCursor()
        cursor.movePosition(QTextCursor.End)
        return cursor

    def _write(self, cursor: QTextCursor, text: str) -> None:
        """Insert text, overwriting anything to the right on the same line.

        This is what makes ``\\r``-style progress lines redraw in place instead
        of stacking up one line per update.
        """
        for line_index, part in enumerate(text.split("\n")):
            if line_index:
                cursor.movePosition(QTextCursor.EndOfBlock)
                cursor.insertBlock()
            if not part:
                continue
            # Consume the characters this text would paint over.
            cursor.movePosition(
                QTextCursor.Right, QTextCursor.KeepAnchor, len(part)
            )
            cursor.insertText(part, self._fmt)

    def feed(self, data: str) -> None:
        if not data:
            return
        widget = self.widget
        at_bottom = (
            widget.verticalScrollBar().value() >= widget.verticalScrollBar().maximum() - 4
        )
        cursor = self._cursor()
        cursor.beginEditBlock()

        pos = 0
        for match in ANSI_RE.finditer(data):
            self._emit_plain(cursor, data[pos:match.start()])
            self._handle_escape(cursor, match.group())
            pos = match.end()
        self._emit_plain(cursor, data[pos:])

        cursor.endEditBlock()
        if at_bottom:
            widget.verticalScrollBar().setValue(widget.verticalScrollBar().maximum())

    def _emit_plain(self, cursor: QTextCursor, text: str) -> None:
        if not text:
            return
        # \r returns to column 0 so the next write overwrites the line.
        for index, chunk in enumerate(text.split("\r")):
            if index:
                cursor.movePosition(QTextCursor.StartOfBlock)
            if chunk:
                self._write(cursor, chunk)

    def _handle_escape(self, cursor: QTextCursor, seq: str) -> None:
        if not seq.startswith("\x1b["):
            return  # OSC title / two-char escapes: nothing useful in a log pane
        final, body = seq[-1], seq[2:-1]
        if final == "m":
            self._apply_sgr(body)
        elif final == "K":
            mode = body or "0"
            if mode in ("0", ""):  # erase to end of line
                cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
        elif final == "J" and body in ("2", "3"):
            self.widget.clear()
        # Cursor moves, ?25l/h visibility, scroll regions: intentionally ignored.
