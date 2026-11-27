from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QTextEdit, QToolButton, QVBoxLayout, QWidget
from pygments.lexers import get_lexer_for_filename
from pygments.styles import get_style_by_name
from pygments.util import ClassNotFound

from editor.source_map import MARKER

CONTEXT_LINES = 3  # lines kept above a section taller than the view when it scrolls there
_STYLE = get_style_by_name("default")


def _token_rows(path: Path, lines: list[str]) -> list[list[tuple]] | None:
    """(token type, text) pieces for each line, lexed as one file so multi-line strings stay correct."""
    try:
        lexer = get_lexer_for_filename(path.name, stripnl=False)
    except ClassNotFound:
        return None
    rows: list[list[tuple]] = [[]]
    for token, value in lexer.get_tokens("\n".join(lines)):
        for number, part in enumerate(value.split("\n")):
            if number:
                rows.append([])
            if part:
                rows[-1].append((token, part))
    return rows


class CodeView(QPlainTextEdit):
    """Read-only listing of the source files; the code of the selected node is tinted, the rest greyed."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
        palette = self.palette()
        self._grey = palette.color(QPalette.ColorRole.PlaceholderText)
        self._tint = QColor(palette.color(QPalette.ColorRole.Highlight))
        self._tint.setAlpha(40)
        self._token_formats: dict = {}
        self._shown: list = []  # (path, lines) of what the document was built from
        self._file_blocks: list[tuple[int, int]] = []  # first and last block of each file's code
        self._file_names: list[str] = []  # shown path of each file, parallel to _file_blocks
        self._markers: list[int] = []  # blocks of the tag comment lines
        self._own: list[tuple[int, int]] = []  # sections of the highlighted node
        self._current = 0  # index in _own of the section last scrolled to
        # Strip pinned above the text: section buttons, below them the path of the file at the top of the view.
        self._strip = QWidget(self)
        layout = QVBoxLayout(self._strip)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self._prev = self._tool_button("Prev", "Previous section of the selected box", lambda: self._step(-1))
        self._next = self._tool_button("Next", "Next section of the selected box", lambda: self._step(1))
        self._count = QLabel()  # "x of Y": the section last scrolled to and how many the box has
        count_palette = self._count.palette()
        count_palette.setColor(QPalette.ColorRole.WindowText, self._grey)
        self._count.setPalette(count_palette)
        self._hide = self._tool_button("Hide Markers", "Hide the tag comment lines", self._apply_markers)
        self._hide.setCheckable(True)
        self._hide.setChecked(True)
        for widget in (self._prev, self._count, self._next, self._hide):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        self._header = QLabel()
        font = self.font()
        font.setBold(True)
        self._header.setFont(font)
        layout.addWidget(self._header)
        self._strip.setFixedHeight(self._hide.sizeHint().height() + self._header.fontMetrics().lineSpacing() + 4)
        self.setViewportMargins(0, self._strip.height(), 0, 0)
        self.verticalScrollBar().valueChanged.connect(self._update_header)
        self._sections: list[tuple[int, int, str]] = []  # first and last block, tag; in document order
        self._enable_steps()

    def _tool_button(self, text: str, tip: str, slot) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button.clicked.connect(slot)
        return button

    def set_files(self, root: Path, files: list[tuple[Path, list[str], list[tuple[str, int, int]]]]) -> None:
        """Show whole files as returned by source_map.scan; paths are shown relative to root.

        Nothing happens when the text is the same as before, so the view does not jump.
        """
        shown = [(path, lines) for path, lines, _ in files]
        if shown == self._shown:
            return
        self._shown = shown
        scroll = self.verticalScrollBar().value()
        self.clear()
        self._file_blocks, self._file_names, self._sections, self._markers, self._own = [], [], [], [], []
        cursor = QTextCursor(self.document())

        def add(pieces: list[tuple[str, QTextCharFormat]]) -> int:
            """Append a line made of pieces; returns its block number."""
            if cursor.blockNumber() or cursor.position():
                cursor.insertBlock()
            for text, fmt in pieces:
                cursor.insertText(text, fmt)
            return cursor.blockNumber()

        grey = QTextCharFormat()
        grey.setForeground(self._grey)
        header = QTextCharFormat()
        header.setFontWeight(QFont.Weight.Bold)

        for index, (path, lines, sections) in enumerate(files):
            if index:
                add([("", grey)])
            try:
                shown_path = path.relative_to(root)
            except ValueError:
                shown_path = path
            add([(str(shown_path), header)])
            rows = _token_rows(path, lines)
            width = len(str(len(lines)))
            base = None
            for number, line in enumerate(lines):
                pieces = [(f"{number + 1:>{width}}  ", grey)]
                if rows is None:
                    pieces.append((line, QTextCharFormat()))
                else:
                    pieces += [(text, self._format(token)) for token, text in rows[number]]
                block = add(pieces)
                base = block if base is None else base
                if MARKER.match(line):
                    self._markers.append(block)
            self._file_blocks.append((base, base + len(lines) - 1))
            self._file_names.append(str(shown_path))
            self._sections += [(base + first, base + last, tag) for tag, first, last in sections]
        self.setExtraSelections([])
        self._enable_steps()
        self._apply_markers()
        self.verticalScrollBar().setValue(scroll)
        self._update_header()

    def _apply_markers(self) -> None:
        """Hide or show the tag comment lines; block numbers stay, only the visual lines change."""
        document = self.document()
        for number in self._markers:
            document.findBlockByNumber(number).setVisible(not self._hide.isChecked())
        document.markContentsDirty(0, document.characterCount())
        self.viewport().update()
        self._update_header()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        rect = self.contentsRect()
        self._strip.setGeometry(rect.left(), rect.top(), rect.width(), self._strip.height())

    def _update_header(self) -> None:
        """Show the path of the file the first visible line belongs to."""
        top = self.firstVisibleBlock().blockNumber()
        name = ""
        for (first, last), path in zip(self._file_blocks, self._file_names):
            # Empty while the file's own path line (first - 1) is the top line, or the name shows twice.
            if first <= top <= last + 1:  # last + 1 is the blank line before the next file
                name = path
        self._header.setText(name)

    def highlight(self, node_id: str | None) -> None:
        """Tint the code tagged for the node and grey the rest, and scroll to its section nearest the view.

        A section already fully in view wins and nothing scrolls. Without a node, or without code
        for it, the files are shown plainly.
        """
        own = [(first, last) for first, last, tag in self._sections if node_id and node_id.startswith(tag)]
        self._own, self._current = own, 0
        if not own:
            self._enable_steps()
            self.setExtraSelections([])
            return
        tint = QTextCharFormat()
        tint.setBackground(self._tint)
        tint.setProperty(QTextFormat.Property.FullWidthSelection, True)
        grey = QTextCharFormat()
        grey.setForeground(self._grey)
        selections = []
        for first, last in self._file_blocks:
            next_block = first
            for start, end in (r for r in own if first <= r[0] <= last):
                if start > next_block:
                    selections.append(self._selection(next_block, start - 1, grey))
                selections.append(self._selection(start, end, tint))
                next_block = max(next_block, end + 1)
            if next_block <= last:
                selections.append(self._selection(next_block, last, grey))
        self.setExtraSelections(selections)
        bar = self.verticalScrollBar()
        view_top, view_end = bar.value(), bar.value() + bar.pageStep()

        def distance(index: int) -> tuple[int, bool]:
            """Visual lines between the section and the view; ties go to a section fully in view."""
            top, height = self._lines(*own[index])
            gap = max(0, top - view_end, view_top - (top + height))
            return gap, not (view_top <= top and top + height <= view_end)

        self._current = min(range(len(own)), key=distance)
        self._enable_steps()
        self._reveal(*own[self._current], only_if_hidden=True)

    def _enable_steps(self) -> None:
        self._prev.setEnabled(bool(self._own))
        self._next.setEnabled(bool(self._own))
        self._count.setText(f"{self._current + 1} of {len(self._own)}" if self._own else "")

    def _step(self, delta: int) -> None:
        """Scroll to the previous or next section of the highlighted node, wrapping around."""
        if self._own:
            self._current = (self._current + delta) % len(self._own)
            self._reveal(*self._own[self._current])
            self._enable_steps()

    def _reveal(self, first: int, last: int, only_if_hidden: bool = False) -> None:
        """Centre blocks first..last in the view, or show their start if they are taller than it."""
        top, height = self._lines(first, last)
        bar = self.verticalScrollBar()
        page = bar.pageStep()
        if only_if_hidden and bar.value() <= top and top + height <= bar.value() + page:
            return
        if height <= page:
            bar.setValue(max(top - (page - height) // 2, 0))
        else:
            bar.setValue(max(top - CONTEXT_LINES, 0))

    def _lines(self, first: int, last: int) -> tuple[int, int]:
        """First visual line and height in visual lines of blocks first..last."""
        # The scroll bar counts visual lines, which differ from block numbers while markers are hidden.
        document = self.document()
        top = document.findBlockByNumber(first).firstLineNumber()
        end = document.findBlockByNumber(last)
        return top, end.firstLineNumber() + end.lineCount() - top

    def _selection(self, first: int, last: int, fmt: QTextCharFormat) -> QTextEdit.ExtraSelection:
        """Selection covering blocks first..last."""
        cursor = QTextCursor(self.document().findBlockByNumber(first))
        cursor.movePosition(QTextCursor.MoveOperation.NextBlock, QTextCursor.MoveMode.KeepAnchor, last - first)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        selection.cursor = cursor
        selection.format = fmt
        return selection

    def _format(self, token) -> QTextCharFormat:
        if token not in self._token_formats:
            style = _STYLE.style_for_token(token)
            fmt = QTextCharFormat()
            if style["color"]:
                fmt.setForeground(QColor(f"#{style['color']}"))
            if style["bold"]:
                fmt.setFontWeight(QFont.Weight.Bold)
            fmt.setFontItalic(bool(style["italic"]))
            self._token_formats[token] = fmt
        return self._token_formats[token]
