"""Dialogs: create a table, import a CSV file."""

import csv
import os
import re
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView,
                               QApplication,
                               QCheckBox,
                               QComboBox,
                               QDialog,
                               QDialogButtonBox,
                               QFormLayout,
                               QHBoxLayout,
                               QHeaderView,
                               QLabel,
                               QLineEdit,
                               QMessageBox,
                               QPushButton,
                               QStyledItemDelegate,
                               QTableWidget,
                               QTableWidgetItem,
                               QVBoxLayout)

from py_sqlite_editor.database import COLUMN_TYPES, ColumnDef, build_create_table_sql, read_csv, unique_column_names
from py_sqlite_editor.widgets import SqlEditor

ERROR_STYLE = 'color: #e5534b;'


class _TypeDelegate(QStyledItemDelegate):
    """Editable combo box with the common column types."""

    def createEditor(self, parent, option, index):
        combo = QComboBox(parent)
        combo.setEditable(True)
        combo.addItems(COLUMN_TYPES)
        return combo

    def setEditorData(self, editor, index):
        editor.setCurrentText(index.data() or '')

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText().strip())


class CreateTableDialog(QDialog):
    NAME, TYPE, PK, AI, NOT_NULL, UNIQUE, DEFAULT = range(7)
    HEADERS = ('Name', 'Type', 'PK', 'AI', 'Not Null', 'Unique', 'Default')
    HEADER_TIPS = {PK: 'Primary key', AI: 'Autoincrement (single INTEGER primary key only)',
                   DEFAULT: "Default value, e.g. 0, 'text', CURRENT_TIMESTAMP or (datetime('now'))"}

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.table_name = ''
        self.setWindowTitle('Create Table')
        self.resize(780, 580)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText('Table name')
        self.name_edit.textChanged.connect(self.update_preview)

        self.grid = QTableWidget(0, len(self.HEADERS))
        self.grid.setHorizontalHeaderLabels(self.HEADERS)
        for column, tip in self.HEADER_TIPS.items():
            self.grid.horizontalHeaderItem(column).setToolTip(tip)
        self.grid.setItemDelegateForColumn(self.TYPE, _TypeDelegate(self.grid))
        self.grid.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.verticalHeader().setVisible(False)
        header = self.grid.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self.NAME, QHeaderView.Stretch)
        header.setSectionResizeMode(self.DEFAULT, QHeaderView.Stretch)
        self.grid.itemChanged.connect(self.update_preview)

        column_buttons = QHBoxLayout()
        for text, slot in (('Add Column', self.add_column), ('Remove Column', self.remove_column),
                           ('Move Up', lambda: self.move_column(-1)), ('Move Down', lambda: self.move_column(1))):
            button = QPushButton(text)
            button.clicked.connect(lambda checked=False, slot=slot: slot())
            column_buttons.addWidget(button)
        column_buttons.addStretch()

        self.preview = SqlEditor(read_only=True)
        self.preview.setMaximumHeight(170)
        self.error_label = QLabel()
        self.error_label.setStyleSheet(ERROR_STYLE)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText('Create')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow('Table name:', self.name_edit)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.grid, 1)
        layout.addLayout(column_buttons)
        layout.addWidget(QLabel('SQL:'))
        layout.addWidget(self.preview)
        layout.addWidget(self.error_label)
        layout.addWidget(self.buttons)

        self._add_row('id', 'INTEGER', primary_key=True, autoincrement=True)
        self.name_edit.setFocus()

    @staticmethod
    def _check_item(checked):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        return item

    def _add_row(self, name='', column_type='TEXT', primary_key=False, autoincrement=False):
        row = self.grid.rowCount()
        self.grid.blockSignals(True)
        self.grid.insertRow(row)
        self.grid.setItem(row, self.NAME, QTableWidgetItem(name))
        self.grid.setItem(row, self.TYPE, QTableWidgetItem(column_type))
        for column, checked in ((self.PK, primary_key), (self.AI, autoincrement),
                                (self.NOT_NULL, False), (self.UNIQUE, False)):
            self.grid.setItem(row, column, self._check_item(checked))
        self.grid.setItem(row, self.DEFAULT, QTableWidgetItem(''))
        self.grid.blockSignals(False)
        self.update_preview()
        return row

    def add_column(self):
        row = self._add_row()
        self.grid.setCurrentCell(row, self.NAME)
        self.grid.editItem(self.grid.item(row, self.NAME))

    def remove_column(self):
        row = self.grid.currentRow()
        if row >= 0:
            self.grid.removeRow(row)
            self.update_preview()

    def move_column(self, offset):
        row = self.grid.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self.grid.rowCount():
            return
        self.grid.blockSignals(True)
        for column in range(self.grid.columnCount()):
            item = self.grid.takeItem(row, column)
            self.grid.setItem(row, column, self.grid.takeItem(target, column))
            self.grid.setItem(target, column, item)
        self.grid.blockSignals(False)
        self.grid.setCurrentCell(target, max(self.grid.currentColumn(), 0))
        self.update_preview()

    def columns(self):
        def text(row, column):
            return self.grid.item(row, column).text()

        def checked(row, column):
            return self.grid.item(row, column).checkState() == Qt.Checked

        return [ColumnDef(text(row, self.NAME), text(row, self.TYPE), checked(row, self.PK), checked(row, self.AI),
                          checked(row, self.NOT_NULL), checked(row, self.UNIQUE), text(row, self.DEFAULT))
                for row in range(self.grid.rowCount())]

    def update_preview(self, *_):
        try:
            sql, error = build_create_table_sql(self.name_edit.text(), self.columns()), ''
        except ValueError as exception:
            sql, error = '', str(exception)
        self.preview.setPlainText(sql)
        self.error_label.setText(error)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not error)

    def accept(self):
        try:
            self.db.execute_write(build_create_table_sql(self.name_edit.text(), self.columns()))
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, 'Create Table', f'Cannot create the table:\n{error}')
            return
        self.table_name = self.name_edit.text().strip()
        super().accept()


ENCODINGS = (('UTF-8', 'utf-8-sig'), ('Windows-1252', 'cp1252'), ('Latin-1', 'latin-1'))
DELIMITERS = (('Auto-detect', None), ('Comma  ,', ','), ('Semicolon  ;', ';'), ('Tab', '\t'), ('Pipe  |', '|'))
PREVIEW_ROWS = 50


def _table_name_from(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r'\W+', '_', stem).strip('_') or 'imported'


class ImportCsvDialog(QDialog):
    """Import a CSV file into a new table (column types are guessed) or an existing one."""

    def __init__(self, db, path, tables, table='', parent=None):
        super().__init__(parent)
        self.db = db
        self.path = path
        self.tables = list(tables)
        self.table_name = ''
        self.imported = 0
        self.setWindowTitle('Import CSV')
        self.resize(860, 580)

        self.table_combo = QComboBox()
        self.table_combo.setEditable(True)
        self.table_combo.addItems(self.tables)
        self.table_combo.setCurrentText(table or _table_name_from(path))
        self.table_combo.setMinimumWidth(260)
        self.table_combo.currentTextChanged.connect(self.update_target)
        self.target_label = QLabel()

        self.delimiter_combo = QComboBox()
        for label, value in DELIMITERS:
            self.delimiter_combo.addItem(label, value)
        self.encoding_combo = QComboBox()
        for label, value in ENCODINGS:
            self.encoding_combo.addItem(label, value)
        self.header_check = QCheckBox('First row contains column names')
        self.header_check.setChecked(True)
        self.null_check = QCheckBox('Import empty values as NULL')
        self.null_check.setChecked(True)
        self.delimiter_combo.currentIndexChanged.connect(self.update_preview)
        self.encoding_combo.currentIndexChanged.connect(self.update_preview)
        self.header_check.toggled.connect(self.update_preview)

        self.preview = QTableWidget()
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview.setAlternatingRowColors(True)
        self.error_label = QLabel()
        self.error_label.setStyleSheet(ERROR_STYLE)
        self.error_label.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText('Import')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        file_label = QLabel(path)
        file_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        table_row = QHBoxLayout()
        table_row.addWidget(self.table_combo)
        table_row.addWidget(self.target_label, 1)
        form = QFormLayout()
        form.addRow('File:', file_label)
        form.addRow('Table:', table_row)
        form.addRow('Delimiter:', self.delimiter_combo)
        form.addRow('Encoding:', self.encoding_combo)
        form.addRow('', self.header_check)
        form.addRow('', self.null_check)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel(f'Preview (first {PREVIEW_ROWS} rows):'))
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.error_label)
        layout.addWidget(self.buttons)

        self.update_target()
        self.update_preview()

    def _read(self, limit=None):
        return read_csv(self.path, self.delimiter_combo.currentData(), self.encoding_combo.currentData(), limit)

    def _existing_table(self, name):
        return next((table for table in self.tables if table.lower() == name.lower()), None)

    def update_target(self, *_):
        name = self.table_combo.currentText().strip()
        if not name:
            text = 'Enter a table name.'
        elif self._existing_table(name):
            text = 'The rows are added to this existing table.'
        else:
            text = 'A new table is created.'
        self.target_label.setText(text)

    def update_preview(self, *_):
        error = ''
        try:
            rows = self._read(PREVIEW_ROWS + 1)
        except (OSError, ValueError, csv.Error) as exception:
            rows, error = [], f'Cannot read the file: {exception}'
        if not rows and not error:
            error = 'The file is empty.'
        header = self.header_check.isChecked()
        names = rows[0] if header and rows else []
        data = rows[1:] if header else rows[:PREVIEW_ROWS]
        width = max((len(row) for row in rows), default=0)

        self.preview.clear()
        self.preview.setColumnCount(width)
        self.preview.setRowCount(len(data))
        self.preview.setHorizontalHeaderLabels(unique_column_names(names, width))
        for row_number, row in enumerate(data):
            for column, value in enumerate(row):
                self.preview.setItem(row_number, column, QTableWidgetItem(value))
        self.preview.resizeColumnsToContents()
        self.error_label.setText(error)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not error)

    def accept(self):
        name = self.table_combo.currentText().strip()
        if not name:
            QMessageBox.warning(self, 'Import CSV', 'Enter a table name.')
            return
        error = None
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.imported = self.db.import_csv(name, self._read(), self.header_check.isChecked(),
                                               self.null_check.isChecked())
        except (OSError, ValueError, csv.Error, sqlite3.Error) as exception:
            error = exception
        finally:
            QApplication.restoreOverrideCursor()
        if error is not None:
            QMessageBox.warning(self, 'Import CSV', f'Import failed:\n{error}')
            return
        self.table_name = self._existing_table(name) or name
        super().accept()
