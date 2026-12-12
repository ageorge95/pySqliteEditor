"""Main window: schema tree with the SQL of the selected object, 'Browse Data' and 'Execute SQL' tabs."""

import os
import platform
import sqlite3
import time

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import QSettings, Qt, QTimer, qVersion
from PySide6.QtGui import QAction, QActionGroup, QFont, QGuiApplication
from PySide6.QtWidgets import (QApplication,
                               QLabel,
                               QMainWindow,
                               QMenu,
                               QMessageBox,
                               QSplitter,
                               QStyle,
                               QTabWidget,
                               QTreeWidget,
                               QTreeWidgetItem)

from py_sqlite_editor.browse_tab import BrowseTab
from py_sqlite_editor.database import OBJECT_TYPES, Database, ExportCancelled, ExportRestarted
from py_sqlite_editor.dialogs import CreateTableDialog, ImportCsvDialog
from py_sqlite_editor.export import ExportStatus, ExportThread, format_size
from py_sqlite_editor.sql_tab import SqlTab
from py_sqlite_editor.theme import THEMES, apply_theme
from py_sqlite_editor.widgets import (SqlEditor,
                                      add_menu_action,
                                      ask_open_path,
                                      ask_save_path,
                                      make_action,
                                      theme_icon)

DB_FILTER = 'SQLite databases (*.db *.sqlite *.sqlite3 *.db3);;All files (*)'
CSV_FILTER = 'CSV files (*.csv *.tsv *.txt);;All files (*)'
HOMEPAGE = 'https://github.com/ageorge95/pySqliteEditor'
MAX_RECENT = 10
OBJECT_ROLE = Qt.UserRole  # tree items: ('group', type) / (type, name) / ('column', table, column)
GROUPS = (('table', 'Tables'), ('view', 'Views'), ('index', 'Indexes'), ('trigger', 'Triggers'))


class MainWindow(QMainWindow):
    def __init__(self, app_name, version, path=None):
        super().__init__()
        self.app_name = app_name
        self.version = version
        self.db = None
        self.objects = {}  # (type, name) -> SchemaObject
        self.export_thread = None
        self._closing = False
        self.theme = 'System'
        self._applying_theme = False
        self.settings = QSettings()
        self.resize(1280, 800)
        self.setAcceptDrops(True)

        self._create_actions()
        self._create_widgets()
        self._create_menus()
        self._create_toolbar()

        self.export_status = ExportStatus()
        self.statusBar().addPermanentWidget(self.export_status)
        self.read_only_label = QLabel('Read-only')
        self.read_only_label.setStyleSheet('font-weight: bold; padding: 0 6px;')
        self.read_only_label.setToolTip('Opened read-only: the database file is never written to '
                                        'or locked for writing.')
        self.statusBar().addPermanentWidget(self.read_only_label)
        self.pending_label = QLabel('●  Uncommitted changes')
        self.pending_label.setStyleSheet('color: #e8a23a; font-weight: bold; padding: 0 6px;')
        self.pending_label.setToolTip('Write Changes (Ctrl+S) saves them, Revert Changes discards them.')
        self.statusBar().addPermanentWidget(self.pending_label)
        self.statusBar().addPermanentWidget(QLabel(f'SQLite {sqlite3.sqlite_version}  '))

        theme = self.settings.value('theme', 'System')
        self.set_theme(theme if theme in THEMES else 'System')
        hints = QGuiApplication.styleHints()
        if hasattr(hints, 'colorSchemeChanged'):
            hints.colorSchemeChanged.connect(lambda *_: self._on_color_scheme_changed())

        self._restore_layout()
        self.update_state()
        if path:
            QTimer.singleShot(0, lambda: self.open_database(path))

    # ------------------------------------------------------------ construction

    def _create_actions(self):
        self.new_action = make_action(self, '&New Database…', self.new_database,
                                      theme_icon('DocumentNew', QStyle.SP_FileIcon), ['Ctrl+N'],
                                      'Create a new database file')
        self.open_action = make_action(self, '&Open Database…', self.open_database_dialog,
                                       theme_icon('DocumentOpen', QStyle.SP_DialogOpenButton), ['Ctrl+O'],
                                       'Open a database file')
        self.open_read_only_action = make_action(self, 'Open Read-&Only…',
                                                 lambda: self.open_database_dialog(read_only=True),
                                                 shortcuts=['Ctrl+Shift+O'],
                                                 tip='Open a database without ever writing to it, '
                                                     'e.g. one that other programs are using')
        self.close_action = make_action(self, '&Close Database', self.close_database, tip='Close the database')
        self.export_action = make_action(self, '&Export Database…', self.export_database,
                                         theme_icon('DocumentSaveAs', QStyle.SP_DriveHDIcon),
                                         tip='Save a copy of the database without disturbing other programs '
                                             'that use it')
        self.write_action = make_action(self, '&Write Changes', self.write_changes,
                                        theme_icon('DocumentSave', QStyle.SP_DialogSaveButton), ['Ctrl+S'],
                                        'Write all pending changes to the database file')
        self.revert_action = make_action(self, '&Revert Changes', self.revert_changes,
                                         theme_icon('DocumentRevert', QStyle.SP_DialogResetButton),
                                         tip='Discard all changes made since the last write')
        self.exit_action = make_action(self, 'E&xit', self.close, shortcuts=['Ctrl+Q'])
        self.create_table_action = make_action(self, 'Create &Table…', self.create_table,
                                               theme_icon('InsertText', QStyle.SP_FileDialogDetailedView),
                                               tip='Create a new table')
        self.import_action = make_action(self, '&Import CSV…', lambda: self.import_csv(),
                                         theme_icon('GoDown', QStyle.SP_ArrowDown),
                                         tip='Import a CSV file into a new or an existing table')
        self.refresh_action = make_action(self, '&Refresh', self.refresh,
                                          theme_icon('ViewRefresh', QStyle.SP_BrowserReload), ['Ctrl+R'],
                                          'Read the schema and the shown table again')
        self.execute_action = make_action(self, '&Execute SQL', self.execute_sql,
                                          theme_icon('MediaPlaybackStart', QStyle.SP_MediaPlay),
                                          ['Ctrl+Return', 'Ctrl+Enter', 'F5'],
                                          "Execute the SQL of the 'Execute SQL' tab (Ctrl+Enter, F5)")
        self.about_action = make_action(self, '&About', self.about)

    def _create_widgets(self):
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['Name', 'Details'])
        self.tree.setColumnWidth(0, 190)
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_tree_menu)
        self.tree.itemDoubleClicked.connect(lambda item, _column: self._browse_item(item))
        self.tree.currentItemChanged.connect(lambda item, _previous: self._show_sql(item))

        self.sql_view = SqlEditor(read_only=True)
        self.sql_view.setPlaceholderText('Select an object to see its SQL.')

        self.left_splitter = QSplitter(Qt.Vertical)
        self.left_splitter.addWidget(self.tree)
        self.left_splitter.addWidget(self.sql_view)
        self.left_splitter.setSizes([520, 180])

        self.browse_tab = BrowseTab()
        self.browse_tab.changed.connect(self.update_state)
        self.browse_tab.message.connect(lambda text: self.statusBar().showMessage(text, 8000))

        self.sql_tab = SqlTab(lambda: self.db)
        self.sql_tab.executed.connect(self._after_sql)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.browse_tab, 'Browse Data')
        self.tabs.addTab(self.sql_tab, 'Execute SQL')
        self.tabs.currentChanged.connect(lambda _index: self.update_state())

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.addWidget(self.left_splitter)
        self.main_splitter.addWidget(self.tabs)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([310, 970])
        self.setCentralWidget(self.main_splitter)

    def _create_menus(self):
        menu = self.menuBar().addMenu('&File')
        menu.addActions([self.new_action, self.open_action, self.open_read_only_action])
        self.recent_menu = menu.addMenu('Open &Recent')
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        menu.addAction(self.close_action)
        menu.addSeparator()
        menu.addActions([self.write_action, self.revert_action])
        menu.addSeparator()
        menu.addAction(self.export_action)
        menu.addSeparator()
        menu.addAction(self.exit_action)

        menu = self.menuBar().addMenu('&Database')
        menu.addActions([self.create_table_action, self.import_action])
        menu.addSeparator()
        menu.addAction(self.refresh_action)

        # Not in a menu, but added to the window so that its shortcuts (Ctrl+Enter, F5) still work.
        self.addAction(self.execute_action)

        menu = self.menuBar().addMenu('&View')
        theme_menu = menu.addMenu('&Theme')
        group = QActionGroup(self)
        self.theme_actions = {}
        for theme in THEMES:
            action = QAction(theme, self, checkable=True)
            action.triggered.connect(lambda checked=False, theme=theme: self.set_theme(theme))
            group.addAction(action)
            theme_menu.addAction(action)
            self.theme_actions[theme] = action

        menu = self.menuBar().addMenu('&Help')
        menu.addAction(self.about_action)

    def _create_toolbar(self):
        toolbar = self.addToolBar('Main')
        toolbar.setObjectName('main_toolbar')
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toolbar.addActions([self.new_action, self.open_action])
        toolbar.addSeparator()
        toolbar.addActions([self.write_action, self.revert_action])
        toolbar.addSeparator()
        toolbar.addActions([self.create_table_action, self.import_action, self.export_action, self.refresh_action])

    # ------------------------------------------------------------ database

    def open_database_dialog(self, read_only=False):
        path = ask_open_path(self, 'Open Database Read-Only' if read_only else 'Open Database', DB_FILTER)
        if path:
            self.open_database(path, read_only=read_only)

    def new_database(self):
        path = ask_save_path(self, 'New Database', 'database.db', DB_FILTER)
        if not path or not self.close_database():
            return
        try:
            # The file dialog already confirmed replacing an existing file.
            for suffix in ('', '-journal', '-wal', '-shm'):
                if os.path.exists(path + suffix):
                    os.remove(path + suffix)
        except OSError as error:
            QMessageBox.critical(self, 'New Database', f'Cannot replace the file:\n{error}')
            return
        self.open_database(path, create=True)

    def open_database(self, path, create=False, read_only=False):
        if not self.close_database():
            return
        try:
            self.db = Database(path, create, read_only)
        except (sqlite3.Error, OSError) as error:
            QMessageBox.critical(self, 'Open Database', f'Cannot open {path}:\n{error}')
            if not os.path.exists(path):
                self._set_recent_files([file for file in self._recent_files() if file != path])
            return
        self._add_recent_file(self.db.path, read_only)
        self.browse_tab.set_database(self.db)
        self.refresh_schema()
        self.update_state()
        self.statusBar().showMessage(f'Opened {self.db.path}' + (' read-only' if read_only else ''), 5000)

    def close_database(self):
        """Close the database, asking about pending changes; return False when cancelled."""
        if self.db is None:
            return True
        if self.db.in_transaction:
            answer = QMessageBox.question(
                self, 'Uncommitted Changes',
                'Some changes were not written to the database yet.\nWrite them before closing?',
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
            if answer == QMessageBox.Cancel or (answer == QMessageBox.Save and not self.write_changes()):
                return False
        self.browse_tab.set_database(None)
        self.db.close()
        self.db = None
        self.refresh_schema()
        self.update_state()
        return True

    def write_changes(self):
        if self.db is None:
            return True
        try:
            self.db.commit()
        except sqlite3.Error as error:
            QMessageBox.critical(self, 'Write Changes', f'Cannot write the changes:\n{error}')
            return False
        self.update_state()
        self.statusBar().showMessage('Changes written.', 5000)
        return True

    def revert_changes(self):
        if self.db is None or not self.db.in_transaction:
            return
        if QMessageBox.question(self, 'Revert Changes',
                                'Discard all changes made since the last write?') != QMessageBox.Yes:
            return
        try:
            self.db.rollback()
        except sqlite3.Error as error:
            QMessageBox.critical(self, 'Revert Changes', f'Cannot revert the changes:\n{error}')
        self.refresh()
        self.statusBar().showMessage('Changes reverted.', 5000)

    def refresh(self):
        self.refresh_schema()
        self.update_state()

    def create_table(self):
        if self.db is None:
            return
        dialog = CreateTableDialog(self.db, self)
        if dialog.exec():
            self.refresh_schema()
            self.browse(dialog.table_name)
            self.update_state()

    def import_csv(self, table=''):
        if self.db is None:
            return
        path = ask_open_path(self, 'Import CSV', CSV_FILTER)
        if not path:
            return
        tables = [name for object_type, name in self.objects if object_type == 'table']
        dialog = ImportCsvDialog(self.db, path, tables, table, self)
        if dialog.exec():
            self.refresh_schema()
            self.browse(dialog.table_name)
            self.update_state()
            self.statusBar().showMessage(f'Imported {dialog.imported:,} row(s) into "{dialog.table_name}".', 8000)

    def export_database(self):
        if self.db is None or self.export_thread is not None:
            return
        if self.db.in_transaction and QMessageBox.information(
                self, 'Export Database',
                'The copy contains only the data already written to the database file: your uncommitted '
                'changes are not included.\n\nWrite them first (Ctrl+S) to include them.',
                QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Ok) != QMessageBox.Ok:
            return
        stem, extension = os.path.splitext(os.path.basename(self.db.path))
        name = f'{stem}_{time.strftime("%Y%m%d_%H%M%S")}{extension or ".db"}'
        path = ask_save_path(self, 'Export Database', name, DB_FILTER)
        if path:
            self._start_export(self.db.path, path)

    def _start_export(self, source, target, snapshot=None):
        thread = ExportThread(source, target, snapshot, self)
        thread.finished.connect(lambda: self._export_finished(thread))
        self.export_thread = thread
        self.export_status.track(thread)
        thread.start()
        self.update_state()

    def _export_finished(self, thread):
        self.export_thread = None
        self.export_status.clear()
        thread.deleteLater()
        if self._closing:
            return
        self.update_state()
        error = thread.error
        if error is None:
            self.statusBar().showMessage(f'Exported the database to {thread.target} '
                                         f'({format_size(thread.result.size)} in {thread.result.elapsed:.1f} s).',
                                         10000)
        elif isinstance(error, ExportCancelled):
            self.statusBar().showMessage('Export cancelled.', 5000)
        elif isinstance(error, ExportRestarted):
            self._ask_export_in_one_go(thread.source, thread.target, error)
        else:
            QMessageBox.warning(self, 'Export Database', f'Export failed:\n{error}')

    def _ask_export_in_one_go(self, source, target, error):
        """A step-wise export keeps starting over: offer to copy in one go, which blocks other writers meanwhile."""
        if error.estimate is None:
            duration = ''
        elif error.estimate < 1:
            duration = ' (less than a second)'
        else:
            duration = f' (about {error.estimate:.0f} s)'
        box = QMessageBox(QMessageBox.Question, 'Export Database',
                          f'Other programs keep changing the database, so the copy had to start over '
                          f'{error.restarts} times.', parent=self)
        box.setInformativeText(f'Copy it in one go? Until the copy is done{duration}, other programs cannot write '
                               'to the database: they wait, or report that the database is locked.\n\n'
                               'Keep Trying copies it again without blocking them.')
        one_go = box.addButton('Copy in One Go', QMessageBox.AcceptRole)
        keep_trying = box.addButton('Keep Trying', QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(keep_trying)
        box.exec()
        if box.clickedButton() in (one_go, keep_trying):
            self._start_export(source, target, snapshot=box.clickedButton() is one_go)
        else:
            self.statusBar().showMessage('Export cancelled.', 5000)

    def export_table(self, name):
        path = ask_save_path(self, 'Export to CSV', f'{name}.csv', CSV_FILTER)
        if not path:
            return
        try:
            count = self.db.export_csv(path, self.db.table_info(name))
        except (sqlite3.Error, OSError, ValueError) as error:
            QMessageBox.warning(self, 'Export to CSV', f'Export failed:\n{error}')
            return
        self.statusBar().showMessage(f'Exported {count:,} row(s) to {path}', 8000)

    def drop_object(self, object_type, name):
        if QMessageBox.question(self, f'Drop {object_type.title()}',
                                f'Drop {object_type} "{name}"?\n\n'
                                'This can be reverted until the changes are written.') != QMessageBox.Yes:
            return
        try:
            self.db.drop(object_type, name)
        except sqlite3.Error as error:
            QMessageBox.warning(self, f'Drop {object_type.title()}', f'Cannot drop "{name}":\n{error}')
            return
        self.refresh()

    # ------------------------------------------------------------ schema tree

    def _tree_items(self, parent=None):
        count = self.tree.topLevelItemCount() if parent is None else parent.childCount()
        for index in range(count):
            item = self.tree.topLevelItem(index) if parent is None else parent.child(index)
            yield item
            yield from self._tree_items(item)

    def refresh_schema(self):
        """Rebuild the tree (keeping expanded items) and the table list of the 'Browse Data' tab."""
        first_fill = self.tree.topLevelItemCount() == 0
        expanded = {item.data(0, OBJECT_ROLE) for item in self._tree_items() if item.isExpanded()}
        current = self.tree.currentItem().data(0, OBJECT_ROLE) if self.tree.currentItem() else None
        self.tree.clear()
        self.objects = {}
        objects = []
        if self.db is not None:
            try:
                objects = self.db.objects()
            except sqlite3.Error as error:
                QMessageBox.warning(self, 'Schema', f'Cannot read the schema:\n{error}')

        bold = QFont(self.tree.font())
        bold.setBold(True)
        for object_type, label in GROUPS if self.db is not None else ():
            members = [item for item in objects if item.type == object_type]
            group = QTreeWidgetItem(self.tree, [f'{label} ({len(members)})'])
            group.setFont(0, bold)
            group.setData(0, OBJECT_ROLE, ('group', object_type))
            group.setFirstColumnSpanned(True)
            for schema_object in members:
                self.objects[(schema_object.type, schema_object.name)] = schema_object
                details = '' if object_type in ('table', 'view') else f'on {schema_object.table}'
                item = QTreeWidgetItem(group, [schema_object.name, details])
                item.setData(0, OBJECT_ROLE, (schema_object.type, schema_object.name))
                item.setToolTip(0, schema_object.name)
                if object_type in ('table', 'view'):
                    self._add_column_items(item, schema_object.name)

        for item in self._tree_items():
            data = item.data(0, OBJECT_ROLE)
            if data in expanded or (first_fill and data in (('group', 'table'), ('group', 'view'))):
                item.setExpanded(True)
            if data == current:
                self.tree.setCurrentItem(item)
        if self.tree.currentItem() is None:
            self.sql_view.clear()
        self.browse_tab.set_tables([name for object_type, name in self.objects if object_type in ('table', 'view')])

    def _add_column_items(self, parent, table):
        try:
            columns = self.db.columns(table)
        except sqlite3.Error:
            columns = []  # e.g. a view on a table that no longer exists
        for column in columns:
            item = QTreeWidgetItem(parent, [column.name, column.describe()])
            item.setData(0, OBJECT_ROLE, ('column', table, column.name))
            item.setToolTip(1, column.describe())

    def _object_of(self, item):
        """The schema object an item stands for (a column stands for its table)."""
        if item is None:
            return None
        data = item.data(0, OBJECT_ROLE)
        if data[0] == 'column':
            data = item.parent().data(0, OBJECT_ROLE)
        return self.objects.get(data)

    def _show_sql(self, item):
        schema_object = self._object_of(item)
        self.sql_view.setPlainText(schema_object.sql if schema_object else '')

    def _browse_item(self, item):
        schema_object = self._object_of(item)
        if schema_object is not None and schema_object.type in ('table', 'view'):
            self.browse(schema_object.name)

    def browse(self, name):
        self.browse_tab.show_table(name)
        self.tabs.setCurrentWidget(self.browse_tab)

    def _show_tree_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None or self.db is None:
            return
        data = item.data(0, OBJECT_ROLE)
        schema_object = self._object_of(item)
        menu = QMenu(self)
        if data == ('group', 'table'):
            menu.addActions([self.create_table_action, self.import_action])
        elif data[0] == 'column':
            add_menu_action(menu, 'Copy Name', lambda: QApplication.clipboard().setText(data[2]))
        elif schema_object is not None:
            object_type, name = schema_object.type, schema_object.name
            writable = not self.db.read_only
            if object_type in ('table', 'view'):
                add_menu_action(menu, 'Browse Data', lambda: self.browse(name))
                add_menu_action(menu, 'Export to CSV…', lambda: self.export_table(name))
                if object_type == 'table':
                    add_menu_action(menu, 'Import CSV into Table…', lambda: self.import_csv(name), writable)
                menu.addSeparator()
            add_menu_action(menu, 'Copy Name', lambda: QApplication.clipboard().setText(name))
            add_menu_action(menu, 'Copy CREATE Statement', lambda: QApplication.clipboard().setText(schema_object.sql))
            if object_type in OBJECT_TYPES:
                menu.addSeparator()
                add_menu_action(menu, f'Drop {object_type.title()}…', lambda: self.drop_object(object_type, name),
                                writable)
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(position))

    # ------------------------------------------------------------ SQL

    def execute_sql(self):
        if self.tabs.currentWidget() is self.sql_tab:
            self.sql_tab.execute()

    def _after_sql(self, changed):
        if changed:
            self.refresh_schema()
        self.update_state()

    # ------------------------------------------------------------ window state

    def update_state(self):
        is_open = self.db is not None
        read_only = is_open and self.db.read_only
        pending = is_open and self.db.in_transaction
        for action in (self.close_action, self.refresh_action):
            action.setEnabled(is_open)
        for action in (self.create_table_action, self.import_action):
            action.setEnabled(is_open and not read_only)
        self.export_action.setEnabled(is_open and self.export_thread is None)
        self.write_action.setEnabled(pending)
        self.revert_action.setEnabled(pending)
        self.execute_action.setEnabled(is_open and self.tabs.currentWidget() is self.sql_tab)
        self.read_only_label.setVisible(read_only)
        self.pending_label.setVisible(pending)
        title = f'{self.app_name} v{self.version}'
        if is_open:
            name = os.path.basename(self.db.path) + (' (read-only)' if read_only else '')
            title = f'{name}[*] - {title}'
        self.setWindowTitle(title)
        self.setWindowModified(pending)

    def set_theme(self, theme):
        self.theme = theme
        self.settings.setValue('theme', theme)
        self.theme_actions[theme].setChecked(True)
        self._applying_theme = True
        try:
            apply_theme(QApplication.instance(), theme)
        finally:
            self._applying_theme = False

    def _on_color_scheme_changed(self):
        if self.theme == 'System' and not self._applying_theme:
            self.set_theme('System')

    def _settings_list(self, key):
        value = self.settings.value(key, [])
        if isinstance(value, str):  # QSettings returns a single string for one-element lists
            value = [value]
        return [str(path) for path in value or []]

    def _recent_files(self):
        return self._settings_list('recent_files')

    def _read_only_files(self):
        """normcase() of the recent files that were last opened read-only."""
        return {os.path.normcase(path) for path in self._settings_list('recent_read_only')}

    def _set_recent_files(self, files, read_only_files=None):
        """Store the recent files; read_only_files (default: unchanged) is a set like _read_only_files()."""
        files = files[:MAX_RECENT]
        if read_only_files is None:
            read_only_files = self._read_only_files()
        self.settings.setValue('recent_files', files)
        self.settings.setValue('recent_read_only', [path for path in files
                                                    if os.path.normcase(path) in read_only_files])

    def _add_recent_file(self, path, read_only):
        key = os.path.normcase(path)
        read_only_files = self._read_only_files() - {key}
        if read_only:
            read_only_files.add(key)
        self._set_recent_files([path] + [file for file in self._recent_files() if os.path.normcase(file) != key],
                               read_only_files)

    def _fill_recent_menu(self):
        self.recent_menu.clear()
        files = self._recent_files()
        read_only_files = self._read_only_files()
        for number, path in enumerate(files, 1):
            read_only = os.path.normcase(path) in read_only_files
            action = add_menu_action(
                self.recent_menu, f'&{number % 10}  {path.replace("&", "&&")}' + ('  (read-only)' if read_only else ''),
                lambda path=path, read_only=read_only: self.open_database(path, read_only=read_only or _shift_held()))
            action.setStatusTip('Hold Shift to open it read-only')
        if files:
            self.recent_menu.addSeparator()
            add_menu_action(self.recent_menu, 'Clear List', lambda: self._set_recent_files([]))
        else:
            add_menu_action(self.recent_menu, 'No recent files', lambda: None, enabled=False)

    def _restore_layout(self):
        for key, restore in (('geometry', self.restoreGeometry),
                             ('main_splitter', self.main_splitter.restoreState),
                             ('left_splitter', self.left_splitter.restoreState)):
            value = self.settings.value(key)
            if value is not None:
                restore(value)

    def _save_layout(self):
        self.settings.setValue('geometry', self.saveGeometry())
        self.settings.setValue('main_splitter', self.main_splitter.saveState())
        self.settings.setValue('left_splitter', self.left_splitter.saveState())

    def about(self):
        QMessageBox.about(
            self, f'About {self.app_name}',
            f'<h3>{self.app_name} v{self.version}</h3>'
            '<p>A simple, modern SQLite editor written in Python with PySide6.</p>'
            f'<p>SQLite {sqlite3.sqlite_version}<br>Qt {qVersion()} / PySide6 {pyside_version}<br>'
            f'Python {platform.python_version()}</p>'
            f'<p><a href="{HOMEPAGE}">{HOMEPAGE}</a></p>')

    # ------------------------------------------------------------ events

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            self.dragMoveEvent(event)

    def dragMoveEvent(self, event):
        # Always a copy: Shift (open read-only) proposes a move, after which the source could delete the file.
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.open_database(paths[0], read_only=bool(event.modifiers() & Qt.ShiftModifier))

    def closeEvent(self, event):
        if self.export_thread is not None and QMessageBox.question(
                self, 'Export Database', 'The database is still being exported.\nCancel the export and exit?'
        ) != QMessageBox.Yes:
            event.ignore()
            return
        if not self.close_database():
            event.ignore()
            return
        if self.export_thread is not None:
            self._closing = True
            self.export_thread.cancel()
            self.export_thread.wait()
        self._save_layout()
        event.accept()


def _shift_held():
    return bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)
