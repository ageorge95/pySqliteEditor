"""'Browse Data' tab: one table or view in an editable grid."""

import sqlite3

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox,
                               QHBoxLayout,
                               QLabel,
                               QLineEdit,
                               QMenu,
                               QMessageBox,
                               QStyle,
                               QToolBar,
                               QVBoxLayout,
                               QWidget)

from py_sqlite_editor.models import BrowseModel
from py_sqlite_editor.widgets import DataView, add_menu_action, ask_save_path, make_action, theme_icon


class BrowseTab(QWidget):
    changed = Signal()  # data was written to the pending transaction
    message = Signal(str)  # status bar message

    def __init__(self, parent=None):
        super().__init__(parent)
        self.db = None
        self.model = None

        self.table_combo = QComboBox()
        self.table_combo.setMinimumWidth(200)
        self.table_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.table_combo.currentTextChanged.connect(lambda name: self.load(name))

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter, e.g.  price > 10 AND name LIKE 'A%'")
        self.filter_edit.setToolTip('An SQL condition (the WHERE clause without WHERE). Enter applies it.')
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.returnPressed.connect(self.apply_filter)
        self.filter_edit.textChanged.connect(self._on_filter_text_changed)

        self.refresh_action = make_action(self, 'Refresh', self.refresh,
                                          theme_icon('ViewRefresh', QStyle.SP_BrowserReload),
                                          tip='Load the table again')
        self.add_action = make_action(self, 'Add Row', self.add_row,
                                      theme_icon('ListAdd', QStyle.SP_FileDialogNewFolder),
                                      tip='Add a row with default values')
        self.delete_action = make_action(self, 'Delete Rows', self.delete_rows,
                                         theme_icon('ListRemove', QStyle.SP_DialogDiscardButton),
                                         tip='Delete the selected rows')
        self.export_action = make_action(self, 'Export CSV…', self.export_csv,
                                         theme_icon('DocumentSaveAs', QStyle.SP_DialogSaveButton),
                                         tip='Export the rows matching the filter, in the shown order')
        toolbar = QToolBar()
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toolbar.addActions([self.refresh_action, self.add_action, self.delete_action, self.export_action])

        bar = QHBoxLayout()
        bar.addWidget(QLabel('Table:'))
        bar.addWidget(self.table_combo)
        bar.addWidget(self.filter_edit, 1)
        bar.addWidget(toolbar)

        self.view = DataView()
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._show_context_menu)
        self.count_label = QLabel()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 4)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.count_label)
        self._update_actions()

    # ------------------------------------------------------------ tables

    def set_database(self, db):
        self.db = db
        self.set_tables([])

    def set_tables(self, names):
        """Fill the table list after a schema change and reload the shown table."""
        current = self.table_combo.currentText()
        self.table_combo.blockSignals(True)
        self.table_combo.clear()
        self.table_combo.addItems(names)
        if current in names:
            self.table_combo.setCurrentText(current)
        self.table_combo.blockSignals(False)
        selected = self.table_combo.currentText()
        self.load(selected, keep_state=bool(selected) and selected == current)

    def show_table(self, name):
        self.table_combo.setCurrentText(name)

    def refresh(self):
        self.load(self.table_combo.currentText(), keep_state=True)

    def load(self, name, keep_state=False):
        """Show table name; keep_state keeps the filter and the sorting."""
        old = self.model
        where, order = (old.where, old.order) if keep_state and old is not None else ('', None)
        self.model = None
        if self.db is not None and name:
            try:
                info = self.db.table_info(name)
            except (sqlite3.Error, ValueError) as error:
                self._show_error(f'Cannot read "{name}": {error}')
            else:
                self.model = self._create_model(info, where, order)

        order = self.model.order if self.model is not None and self.model.order else (-1, False)
        self.view.set_model(self.model, *order)
        if self.model is not None:
            self.view.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())
        if old is not None:
            old.deleteLater()
        self.filter_edit.blockSignals(True)
        self.filter_edit.setText(self.model.where if self.model is not None else '')
        self.filter_edit.blockSignals(False)
        self._update_actions()

    def _create_model(self, info, where, order):
        model = BrowseModel(self.db, info, self)
        model.error.connect(self._show_error)
        model.changed.connect(self.changed)
        for signal in (model.modelReset, model.rowsInserted, model.rowsRemoved):
            signal.connect(lambda *_: self._update_actions())
        model.where = where
        model.order = order if order and order[0] < len(info.columns) else None
        if not model.try_reload() and (model.where or model.order):
            model.where, model.order = '', None  # e.g. the filter uses a column that no longer exists
            model.try_reload()
        return model

    # ------------------------------------------------------------ filter

    def apply_filter(self):
        if self.model is None:
            return
        try:
            self.model.set_filter(self.filter_edit.text().strip())
        except sqlite3.Error as error:
            self._show_error(f'Invalid filter: {error}')

    def _on_filter_text_changed(self, text):
        # The clear button removes the filter right away.
        if not text and self.model is not None and self.model.where:
            self.apply_filter()

    # ------------------------------------------------------------ rows

    def add_row(self):
        if self.model is None or not self.model.info.editable:
            return
        try:
            position = self.model.insert_row()
        except sqlite3.Error as error:
            self._show_error(f'Cannot add a row: {error}')
            return
        if position >= 0:
            index = self.model.index(position, 0)
            self.view.scrollTo(index)
            self.view.setCurrentIndex(index)

    def delete_rows(self):
        rows = self.view.selected_rows()
        if self.model is None or not self.model.info.editable or not rows:
            return
        try:
            self.model.delete_rows(rows)
        except sqlite3.Error as error:
            self._show_error(f'Cannot delete the rows: {error}')

    def set_null(self):
        indexes = self.view.selectionModel().selectedIndexes()
        for index in indexes:
            if self.model.can_edit(index):
                self.model.setData(index, None)

    def export_csv(self):
        if self.model is None:
            return
        info = self.model.info
        path = ask_save_path(self, 'Export CSV', f'{info.name}.csv', 'CSV files (*.csv);;All files (*)')
        if not path:
            return
        try:
            count = self.db.export_csv(path, info, self.model.where, self.model.order)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, 'Export CSV', f'Export failed:\n{error}')
            return
        self.message.emit(f'Exported {count:,} row(s) to {path}')

    # ------------------------------------------------------------ helpers

    def _show_context_menu(self, position):
        if self.model is None:
            return
        editable = self.model.info.editable
        selected = self.view.selectionModel().hasSelection()
        menu = QMenu(self)
        add_menu_action(menu, 'Copy', self.view.copy_selection, selected)
        add_menu_action(menu, 'Set to NULL', self.set_null, editable and selected)
        menu.addSeparator()
        menu.addActions([self.add_action, self.delete_action])
        menu.exec(self.view.viewport().mapToGlobal(position))

    def _show_error(self, text):
        # Deferred: errors can come from inside a model call (e.g. while an editor closes).
        QTimer.singleShot(0, lambda: QMessageBox.warning(self, 'Browse Data', text))

    def _update_actions(self):
        model = self.model
        editable = model is not None and model.info.editable
        selected = model is not None and self.view.selectionModel().hasSelection()
        self.add_action.setEnabled(editable)
        self.delete_action.setEnabled(editable and selected)
        for widget in (self.refresh_action, self.export_action, self.filter_edit):
            widget.setEnabled(model is not None)
        if model is None:
            self.count_label.setText('')
            return
        text = f'{model.total:,} row(s)'
        if model.where:
            text += ' matching the filter'
        if model.info.read_only:
            text += '  ·  read-only database'
        elif not editable:
            text += '  ·  read-only view' if model.info.type == 'view' else '  ·  read-only (no row key)'
        self.count_label.setText(text)
