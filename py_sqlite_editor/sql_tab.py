"""SQL tab: an SQL editor, the result grid of the last query and a message log."""

import os
import sqlite3
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView,
                               QApplication,
                               QMessageBox,
                               QPlainTextEdit,
                               QSplitter,
                               QStyle,
                               QToolBar,
                               QVBoxLayout,
                               QWidget)

from py_sqlite_editor.database import MAX_RESULT_ROWS, is_read_only, split_statements, write_csv
from py_sqlite_editor.models import ResultModel
from py_sqlite_editor.widgets import (DataView,
                                      SqlEditor,
                                      ask_open_path,
                                      ask_save_path,
                                      make_action,
                                      monospace_font,
                                      theme_icon)

SQL_FILTER = 'SQL files (*.sql);;All files (*)'


def _short(statement, length=80):
    text = ' '.join(statement.split())
    return text if len(text) <= length else text[:length - 1] + '…'


class SqlTab(QWidget):
    executed = Signal(bool)  # True when the statements may have changed the database
    title_changed = Signal()

    def __init__(self, get_db, title, parent=None):
        super().__init__(parent)
        self.get_db = get_db
        self.default_title = title
        self.file_path = None

        self.editor = SqlEditor()
        self.editor.setPlaceholderText('Write SQL here. Ctrl+Enter or F5 executes all statements, '
                                       'or only the selected text.')
        self.editor.document().modificationChanged.connect(lambda _: self.title_changed.emit())

        self.results = DataView()
        self.results.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.results.set_model(ResultModel(parent=self))

        self.messages = QPlainTextEdit()
        self.messages.setReadOnly(True)
        self.messages.setFont(monospace_font())
        self.messages.setMaximumBlockCount(2000)

        self.export_action = make_action(self, 'Export Results…', self.export_results,
                                         theme_icon('DocumentSaveAs', QStyle.SP_DialogSaveButton),
                                         tip='Export the result grid to a CSV file')
        self.export_action.setEnabled(False)
        toolbar = QToolBar()
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toolbar.addAction(make_action(self, 'Execute', self.execute,
                                      theme_icon('MediaPlaybackStart', QStyle.SP_MediaPlay),
                                      tip='Execute all statements, or only the selected text (Ctrl+Enter, F5)'))
        toolbar.addSeparator()
        toolbar.addAction(make_action(self, 'Open…', self.open_file,
                                      theme_icon('DocumentOpen', QStyle.SP_DialogOpenButton),
                                      tip='Load an SQL file into this tab'))
        toolbar.addAction(make_action(self, 'Save', self.save_file,
                                      theme_icon('DocumentSave', QStyle.SP_DialogSaveButton),
                                      tip='Save this tab to an SQL file'))
        toolbar.addSeparator()
        toolbar.addAction(self.export_action)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.editor)
        splitter.addWidget(self.results)
        splitter.addWidget(self.messages)
        splitter.setSizes([280, 360, 100])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 2, 6, 4)
        layout.addWidget(toolbar)
        layout.addWidget(splitter, 1)

    # ------------------------------------------------------------ title / file

    def title(self):
        name = os.path.basename(self.file_path) if self.file_path else self.default_title
        return name + ('*' if self.editor.document().isModified() else '')

    def needs_saving(self):
        return self.editor.document().isModified() and bool(self.editor.toPlainText().strip())

    def load_file(self, path):
        try:
            with open(path, encoding='utf-8', errors='replace') as file:
                text = file.read()
        except OSError as error:
            QMessageBox.warning(self, 'Open SQL File', f'Cannot read the file:\n{error}')
            return False
        self.editor.setPlainText(text)
        self.editor.document().setModified(False)
        self.file_path = path
        self.title_changed.emit()
        return True

    def open_file(self):
        if self.needs_saving() and QMessageBox.question(
                self, 'Open SQL File', 'Replace the unsaved text in this tab?') != QMessageBox.Yes:
            return
        path = ask_open_path(self, 'Open SQL File', SQL_FILTER)
        if path:
            self.load_file(path)

    def save_file(self):
        """Save to the tab's file (asking for one the first time); return False when not saved."""
        path = self.file_path or ask_save_path(self, 'Save SQL File', f'{self.default_title}.sql', SQL_FILTER)
        if not path:
            return False
        try:
            with open(path, 'w', encoding='utf-8', newline='') as file:
                file.write(self.editor.toPlainText())
        except OSError as error:
            QMessageBox.warning(self, 'Save SQL File', f'Cannot write the file:\n{error}')
            return False
        self.file_path = path
        self.editor.document().setModified(False)
        self.title_changed.emit()
        return True

    # ------------------------------------------------------------ execution

    def execute(self):
        db = self.get_db()
        if db is None:
            self.log('Open a database first.')
            return
        cursor = self.editor.textCursor()
        sql = cursor.selection().toPlainText() if cursor.hasSelection() else self.editor.toPlainText()
        statements = split_statements(sql)
        if not statements:
            self.log('Nothing to execute.')
            return

        lines, last_result, changed = [], None, False
        started = time.perf_counter()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for number, statement in enumerate(statements, 1):
                prefix = f'[{number}] ' if len(statements) > 1 else ''
                changed = changed or not is_read_only(statement)
                try:
                    result = db.execute(statement)
                except (sqlite3.Error, sqlite3.Warning) as error:
                    lines.append(f'{prefix}Error: {error}')
                    lines.append(f'{" " * len(prefix)}in: {_short(statement)}')
                    break
                lines.append(prefix + self._describe(result))
                if result.columns is not None:
                    last_result = result
        finally:
            QApplication.restoreOverrideCursor()

        self.show_result(last_result)
        elapsed = (time.perf_counter() - started) * 1000
        separator = [''] if self.messages.toPlainText() else []
        self.log(*separator, f'-- {time.strftime("%H:%M:%S")}  {len(statements)} statement(s), {elapsed:.0f} ms',
                 *lines)
        self.executed.emit(changed)

    @staticmethod
    def _describe(result):
        duration = f'{result.elapsed * 1000:.0f} ms'
        if result.columns is None:
            return f'{result.rowcount:,} row(s) affected ({duration})' if result.rowcount >= 0 else f'OK ({duration})'
        text = f'{len(result.rows):,} row(s) returned ({duration})'
        if result.truncated:
            text += f', showing only the first {MAX_RESULT_ROWS:,}'
        return text

    def show_result(self, result):
        old = self.results.model()
        if result is None:
            model = ResultModel(parent=self)
        else:
            model = ResultModel(result.columns, result.rows, self)
        self.results.set_model(model)
        if old is not None:
            old.deleteLater()
        self.export_action.setEnabled(result is not None)

    def log(self, *lines):
        self.messages.appendPlainText('\n'.join(lines))
        scrollbar = self.messages.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def export_results(self):
        model = self.results.model()
        if model is None or not model.columns:
            return
        path = ask_save_path(self, 'Export Results', 'results.csv', 'CSV files (*.csv);;All files (*)')
        if not path:
            return
        try:
            count = write_csv(path, model.columns, model.rows)
        except OSError as error:
            QMessageBox.warning(self, 'Export Results', f'Export failed:\n{error}')
            return
        self.log(f'Exported {count:,} row(s) to {path}')
