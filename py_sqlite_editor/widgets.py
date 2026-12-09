"""Small widgets and helpers shared by the tabs and dialogs."""

import os

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QAction, QFontDatabase, QIcon, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView,
                               QApplication,
                               QFileDialog,
                               QHeaderView,
                               QPlainTextEdit,
                               QStyledItemDelegate,
                               QTableView)

from py_sqlite_editor.highlighter import SqlHighlighter
from py_sqlite_editor.models import RAW_ROLE


def theme_icon(name, fallback):
    """Desktop theme icon (QIcon.ThemeIcon, Qt 6.7+), else a QStyle standard icon."""
    theme_icons = getattr(QIcon, 'ThemeIcon', None)
    if theme_icons is not None and hasattr(theme_icons, name):
        icon = QIcon.fromTheme(getattr(theme_icons, name))
        if not icon.isNull():
            return icon
    return QApplication.style().standardIcon(fallback)


def make_action(parent, text, slot, icon=None, shortcuts=(), tip=None):
    action = QAction(text, parent)
    if icon is not None:
        action.setIcon(icon)
    if shortcuts:
        action.setShortcuts([QKeySequence(shortcut) for shortcut in shortcuts])
    if tip:
        action.setToolTip(tip)
        action.setStatusTip(tip)
    # The wrapper keeps the 'checked' argument of triggered() away from the slot.
    action.triggered.connect(lambda checked=False: slot())
    return action


def add_menu_action(menu, text, slot, enabled=True):
    action = make_action(menu, text, slot)
    action.setEnabled(enabled)
    menu.addAction(action)
    return action


def ask_open_path(parent, title, file_filter):
    settings = QSettings()
    path, _ = QFileDialog.getOpenFileName(parent, title, settings.value('last_dir', ''), file_filter)
    if path:
        settings.setValue('last_dir', os.path.dirname(path))
    return path


def ask_save_path(parent, title, file_name, file_filter):
    settings = QSettings()
    start = os.path.join(settings.value('last_dir', ''), file_name)
    path, _ = QFileDialog.getSaveFileName(parent, title, start, file_filter)
    if path:
        settings.setValue('last_dir', os.path.dirname(path))
    return path


MONOSPACE_FAMILIES = ('Cascadia Mono', 'Consolas', 'JetBrains Mono', 'Menlo', 'DejaVu Sans Mono')


def monospace_font():
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    available = set(QFontDatabase.families())
    family = next((family for family in MONOSPACE_FAMILIES if family in available), None)
    if family:
        font.setFamily(family)
    font.setPointSize(max(font.pointSize(), 10))
    return font


class SqlEditor(QPlainTextEdit):
    """Plain text editor with SQL highlighting that follows the theme."""

    def __init__(self, parent=None, read_only=False):
        super().__init__(parent)
        self.setFont(monospace_font())
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(' '))
        self.setReadOnly(read_only)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth if read_only else QPlainTextEdit.NoWrap)
        self.highlighter = SqlHighlighter(self.document())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.PaletteChange:
            self.highlighter.update_formats()


class CellDelegate(QStyledItemDelegate):
    """Edits single-line values in a line edit and multi-line text in a text box."""

    def createEditor(self, parent, option, index):
        if '\n' in index.data(Qt.EditRole):
            return QPlainTextEdit(parent)
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):
        if isinstance(editor, QPlainTextEdit):
            editor.setPlainText(index.data(Qt.EditRole))
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QPlainTextEdit):
            model.setData(index, editor.toPlainText(), Qt.EditRole)
        else:
            super().setModelData(editor, model, index)

    def updateEditorGeometry(self, editor, option, index):
        if isinstance(editor, QPlainTextEdit):
            rect = option.rect
            rect.setWidth(max(rect.width(), 360))
            rect.setHeight(max(rect.height() * 6, 140))
            editor.setGeometry(rect)
        else:
            super().updateEditorGeometry(editor, option, index)


class DataView(QTableView):
    """Grid for table data and query results: NULL/BLOB aware, Ctrl+C copies as TSV."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setItemDelegate(CellDelegate(self))
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                             | QAbstractItemView.AnyKeyPressed)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setSortIndicatorClearable(True)  # third click on a header removes the sorting
        header.setSortIndicator(-1, Qt.AscendingOrder)
        vertical = self.verticalHeader()
        vertical.setSectionResizeMode(QHeaderView.Fixed)
        vertical.setDefaultSectionSize(self.fontMetrics().height() + 8)
        vertical.setDefaultAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setSortingEnabled(True)

    def set_model(self, model, sort_column=-1, descending=False):
        """Show model with the given sort indicator, without asking the model to sort."""
        self._set_sort_indicator(-1, False)
        old_selection = self.selectionModel()
        self.setModel(model)
        if old_selection is not None:
            old_selection.deleteLater()  # setModel() creates a new one and leaves the old one alive
        self._set_sort_indicator(sort_column, descending)
        self.fit_columns()

    def _set_sort_indicator(self, column, descending):
        header = self.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(column, Qt.DescendingOrder if descending else Qt.AscendingOrder)
        header.blockSignals(False)

    def fit_columns(self, max_width=320):
        self.resizeColumnsToContents()
        header = self.horizontalHeader()
        for column in range(header.count()):
            if header.sectionSize(column) > max_width:
                header.resizeSection(column, max_width)

    def selected_rows(self):
        return sorted({index.row() for index in self.selectionModel().selectedIndexes()}) if self.model() else []

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy):
            self.copy_selection()
        else:
            super().keyPressEvent(event)

    def copy_selection(self):
        indexes = self.selectionModel().selectedIndexes() if self.model() else []
        if not indexes:
            return
        cells = {(index.row(), index.column()): index.data(RAW_ROLE) for index in indexes}
        rows = sorted({row for row, _ in cells})
        columns = sorted({column for _, column in cells})
        lines = ['\t'.join(_clipboard_text(cells.get((row, column))) for column in columns) for row in rows]
        QApplication.clipboard().setText('\n'.join(lines))


def _clipboard_text(value):
    if value is None:
        return ''
    text = value.hex() if isinstance(value, bytes) else str(value)
    if any(char in text for char in '\t\n"'):
        text = '"' + text.replace('"', '""') + '"'  # same quoting as spreadsheets use
    return text
