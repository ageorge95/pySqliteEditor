"""Qt table models: lazily loaded, editable table data and read-only query results."""

import html
import sqlite3

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QFont, QGuiApplication, QPalette

from py_sqlite_editor.database import coerce_value

RAW_ROLE = Qt.UserRole  # the unformatted cell value
MAX_DISPLAY_LENGTH = 300


def display_text(value):
    if value is None:
        return 'NULL'
    if isinstance(value, bytes):
        return f'BLOB ({len(value):,} bytes)'
    text = str(value)
    if len(text) > MAX_DISPLAY_LENGTH:
        text = text[:MAX_DISPLAY_LENGTH] + '…'
    return text.replace('\r\n', '\n').replace('\n', ' ↵ ')


def cell_data(value, role):
    """Data for one cell of a grid, shared by both models."""
    if role == Qt.DisplayRole:
        return display_text(value)
    if role == Qt.EditRole:
        return '' if value is None else str(value)
    if role == RAW_ROLE:
        return value
    if role == Qt.TextAlignmentRole:
        numeric = isinstance(value, (int, float))
        return (Qt.AlignRight if numeric else Qt.AlignLeft) | Qt.AlignVCenter
    special = value is None or isinstance(value, bytes)
    if role == Qt.ForegroundRole and special:
        return QGuiApplication.palette().color(QPalette.PlaceholderText)
    if role == Qt.FontRole and special:
        font = QFont()
        font.setItalic(True)
        return font
    if role == Qt.ToolTipRole and isinstance(value, str) and (len(value) > 60 or '\n' in value):
        return f'<div style="white-space: pre-wrap">{html.escape(value[:2000])}</div>'
    return None


def sort_key(value):
    """Order values like SQLite does: NULL, numbers, text, BLOB."""
    if value is None:
        return 0, 0
    if isinstance(value, (int, float)):
        return 1, value
    if isinstance(value, str):
        return 2, value
    return 3, value


def _ranges(rows):
    """Group sorted row numbers into (first, last) runs."""
    ranges = []
    for row in rows:
        if ranges and ranges[-1][1] == row - 1:
            ranges[-1][1] = row
        else:
            ranges.append([row, row])
    return ranges


class ResultModel(QAbstractTableModel):
    """Read-only rows returned by a query, sortable in memory."""

    def __init__(self, columns=(), rows=(), parent=None):
        super().__init__(parent)
        self.columns = list(columns)
        self._original = list(rows)
        self.rows = self._original

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role=Qt.DisplayRole):
        return cell_data(self.rows[index.row()][index.column()], role) if index.isValid() else None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Vertical:
            return str(section + 1)
        # Qt can ask for sections of the previous model while a view switches models.
        return self.columns[section] if 0 <= section < len(self.columns) else None

    def sort(self, column, order=Qt.AscendingOrder):
        self.layoutAboutToBeChanged.emit()
        if column < 0:
            self.rows = self._original
        else:
            self.rows = sorted(self._original, key=lambda row: sort_key(row[column]),
                               reverse=order == Qt.DescendingOrder)
        self.layoutChanged.emit()


class BrowseModel(QAbstractTableModel):
    """Rows of one table or view, loaded page by page while scrolling.

    Tables with a row key (rowid or primary key) are editable; every change
    goes into the database's pending transaction.
    """

    PAGE_SIZE = 500
    error = Signal(str)
    changed = Signal()  # something was written to the pending transaction

    def __init__(self, db, info, parent=None):
        super().__init__(parent)
        self.db = db
        self.info = info
        self.where = ''
        self.order = None  # (column, descending) or None
        self.total = 0
        self._keys = []
        self._rows = []
        self._offset = 0
        self._more = False
        self._appended = set()  # keys of rows added here; skipped when a later page returns them

    # ------------------------------------------------------------ loading

    def reload(self):
        """Load the first page again; raises sqlite3.Error (the model is then empty)."""
        self.beginResetModel()
        self._keys, self._rows, self._appended = [], [], set()
        self._offset, self._more, self.total = 0, True, 0
        try:
            self.total = self.db.count_rows(self.info, self.where)
            self._add(self._read_page())
        except sqlite3.Error:
            self._more = False
            raise
        finally:
            self.endResetModel()

    def try_reload(self):
        """Reload, reporting errors through the error signal; return True on success."""
        try:
            self.reload()
        except sqlite3.Error as error:
            self.error.emit(str(error))
            return False
        return True

    def set_filter(self, where):
        """Apply an SQL condition; raises sqlite3.Error and keeps the old one when it is invalid."""
        self.db.count_rows(self.info, where)
        self.where = where
        self.reload()

    def _read_page(self):
        rows = self.db.select_rows(self.info, self.where, self.order, self.PAGE_SIZE, self._offset)
        self._offset += len(rows)
        self._more = len(rows) == self.PAGE_SIZE
        if self._appended:
            rows = [row for row in rows if self._key_of(row) not in self._appended]
        return rows

    def _key_of(self, row):
        return tuple(row[:len(self.info.key)])

    def _add(self, rows):
        size = len(self.info.key)
        for row in rows:
            self._keys.append(tuple(row[:size]))
            self._rows.append(list(row[size:]))

    def canFetchMore(self, parent=QModelIndex()):
        return not parent.isValid() and self._more

    def fetchMore(self, parent=QModelIndex()):
        if parent.isValid() or not self._more:
            return
        try:
            rows = self._read_page()
        except sqlite3.Error as error:
            self._more = False
            self.error.emit(str(error))
            return
        if rows:
            first = len(self._rows)
            self.beginInsertRows(QModelIndex(), first, first + len(rows) - 1)
            self._add(rows)
            self.endInsertRows()

    def sort(self, column, order=Qt.AscendingOrder):
        new_order = None if column < 0 else (column, order == Qt.DescendingOrder)
        if new_order != self.order:
            self.order = new_order
            self.try_reload()

    # ------------------------------------------------------------ Qt model API

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.info.columns)

    def data(self, index, role=Qt.DisplayRole):
        return cell_data(self._rows[index.row()][index.column()], role) if index.isValid() else None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Vertical:
            return str(section + 1) if role == Qt.DisplayRole else None
        if not 0 <= section < len(self.info.columns):
            return None
        column = self.info.columns[section]
        if role == Qt.DisplayRole:
            return column.name
        if role == Qt.ToolTipRole:
            return column.describe() or None
        if role == Qt.FontRole and column.pk:
            font = QFont()
            font.setBold(True)
            return font
        return None

    def can_edit(self, index):
        return (self.info.editable and not self.info.columns[index.column()].generated
                and not isinstance(self._rows[index.row()][index.column()], bytes))

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and self.can_edit(index):
            flags |= Qt.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.EditRole):
        """Write a cell; value is the edited text, or None for NULL."""
        if role != Qt.EditRole or not index.isValid() or not self.info.editable:
            return False
        row, column = index.row(), index.column()
        old = self._rows[row][column]
        if value is None:
            if old is None:
                return False
        else:
            if value == ('' if old is None else str(old)) and not isinstance(old, bytes):
                return False
            value = coerce_value(value, self.info.columns[column].type)
        try:
            new_row = self.db.update_cell(self.info, self._keys[row], column, value)
        except sqlite3.Error as error:
            self.error.emit(str(error))
            return False
        self.changed.emit()
        if new_row is None:
            self.try_reload()
            return True
        key = self._key_of(new_row)
        if self._keys[row] in self._appended:
            self._appended.discard(self._keys[row])
            self._appended.add(key)
        self._keys[row] = key
        self._rows[row] = list(new_row[len(self.info.key):])
        self.dataChanged.emit(self.index(row, 0), self.index(row, self.columnCount() - 1))
        return True

    # ------------------------------------------------------------ row operations

    def insert_row(self):
        """Insert a row with default values; return its position, or -1 when it is not shown.

        Raises sqlite3.Error (e.g. a NOT NULL column without a default).
        """
        new_row = self.db.insert_row(self.info)
        self.changed.emit()
        if new_row is None:
            self.try_reload()
            return -1
        self._appended.add(self._key_of(new_row))
        position = len(self._rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self._add([new_row])
        self.endInsertRows()
        self.total += 1
        return position

    def delete_rows(self, rows):
        """Delete rows (positions in the model); raises sqlite3.Error."""
        rows = sorted(set(rows))
        self.db.delete_rows(self.info, [self._keys[row] for row in rows])
        self.changed.emit()
        for first, last in reversed(_ranges(rows)):
            self.beginRemoveRows(QModelIndex(), first, last)
            removed = self._keys[first:last + 1]
            del self._keys[first:last + 1]
            del self._rows[first:last + 1]
            self.endRemoveRows()
            for key in removed:
                if key in self._appended:
                    self._appended.discard(key)
                else:
                    self._offset -= 1  # keep the next page aligned with the rows left in the database
        self.total -= len(rows)
