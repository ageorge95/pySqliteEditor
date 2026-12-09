"""Main window: schema tree with the SQL of the selected object, 'Browse Data' tab and SQL tabs."""

import os
import platform
import sqlite3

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
                               QTabBar,
                               QTabWidget,
                               QToolButton,
                               QTreeWidget,
                               QTreeWidgetItem)

from py_sqlite_editor.browse_tab import BrowseTab
from py_sqlite_editor.database import OBJECT_TYPES, Database
from py_sqlite_editor.dialogs import CreateTableDialog, ImportCsvDialog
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
        self.sql_tab_count = 0
        self.theme = 'System'
        self._applying_theme = False
        self.settings = QSettings()
        self.resize(1280, 800)
        self.setAcceptDrops(True)

        self._create_actions()
        self._create_widgets()
        self._create_menus()
        self._create_toolbar()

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
        self.new_sql_tab()
        self.tabs.setCurrentWidget(self.browse_tab)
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
        self.close_action = make_action(self, '&Close Database', self.close_database, tip='Close the database')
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
        self.new_tab_action = make_action(self, '&New SQL Tab', lambda: self.new_sql_tab(),
                                          theme_icon('ListAdd', QStyle.SP_FileDialogNewFolder), ['Ctrl+T'],
                                          'Open a new SQL editor tab')
        self.execute_action = make_action(self, '&Execute SQL', self.execute_sql,
                                          theme_icon('MediaPlaybackStart', QStyle.SP_MediaPlay),
                                          ['Ctrl+Return', 'Ctrl+Enter', 'F5'],
                                          'Execute the SQL of the current tab (Ctrl+Enter, F5)')
        self.close_tab_action = make_action(self, '&Close SQL Tab', lambda: self.close_tab(self.tabs.currentIndex()),
                                            shortcuts=['Ctrl+W'])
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

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.addTab(self.browse_tab, 'Browse Data')
        for side in (QTabBar.LeftSide, QTabBar.RightSide):
            if self.tabs.tabBar().tabButton(0, side):
                self.tabs.tabBar().setTabButton(0, side, None)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(lambda _index: self.update_state())
        new_tab_button = QToolButton()
        new_tab_button.setDefaultAction(self.new_tab_action)
        new_tab_button.setAutoRaise(True)
        self.tabs.setCornerWidget(new_tab_button, Qt.TopRightCorner)

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.addWidget(self.left_splitter)
        self.main_splitter.addWidget(self.tabs)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([310, 970])
        self.setCentralWidget(self.main_splitter)

    def _create_menus(self):
        menu = self.menuBar().addMenu('&File')
        menu.addActions([self.new_action, self.open_action])
        self.recent_menu = menu.addMenu('Open &Recent')
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        menu.addAction(self.close_action)
        menu.addSeparator()
        menu.addActions([self.write_action, self.revert_action])
        menu.addSeparator()
        menu.addAction(self.exit_action)

        menu = self.menuBar().addMenu('&Database')
        menu.addActions([self.create_table_action, self.import_action])
        menu.addSeparator()
        menu.addAction(self.refresh_action)

        menu = self.menuBar().addMenu('&SQL')
        menu.addActions([self.new_tab_action, self.execute_action, self.close_tab_action])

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
        toolbar.addActions([self.create_table_action, self.import_action, self.refresh_action])
        toolbar.addSeparator()
        toolbar.addAction(self.new_tab_action)

    # ------------------------------------------------------------ database

    def open_database_dialog(self):
        path = ask_open_path(self, 'Open Database', DB_FILTER)
        if path:
            self.open_database(path)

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

    def open_database(self, path, create=False):
        if not self.close_database():
            return
        try:
            self.db = Database(path, create)
        except (sqlite3.Error, OSError) as error:
            QMessageBox.critical(self, 'Open Database', f'Cannot open {path}:\n{error}')
            if not os.path.exists(path):
                self._set_recent_files([file for file in self._recent_files() if file != path])
            return
        self._set_recent_files([self.db.path] + [file for file in self._recent_files()
                                                 if os.path.normcase(file) != os.path.normcase(self.db.path)])
        self.browse_tab.set_database(self.db)
        self.refresh_schema()
        self.update_state()
        self.statusBar().showMessage(f'Opened {self.db.path}', 5000)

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
            if object_type in ('table', 'view'):
                add_menu_action(menu, 'Browse Data', lambda: self.browse(name))
                add_menu_action(menu, 'Export to CSV…', lambda: self.export_table(name))
                if object_type == 'table':
                    add_menu_action(menu, 'Import CSV into Table…', lambda: self.import_csv(name))
                menu.addSeparator()
            add_menu_action(menu, 'Copy Name', lambda: QApplication.clipboard().setText(name))
            add_menu_action(menu, 'Copy CREATE Statement', lambda: QApplication.clipboard().setText(schema_object.sql))
            if object_type in OBJECT_TYPES:
                menu.addSeparator()
                add_menu_action(menu, f'Drop {object_type.title()}…', lambda: self.drop_object(object_type, name))
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(position))

    # ------------------------------------------------------------ SQL tabs

    def _sql_tabs(self):
        return [self.tabs.widget(index) for index in range(self.tabs.count())
                if isinstance(self.tabs.widget(index), SqlTab)]

    def new_sql_tab(self, path=None):
        self.sql_tab_count += 1
        tab = SqlTab(lambda: self.db, f'SQL {self.sql_tab_count}')
        tab.executed.connect(self._after_sql)
        tab.title_changed.connect(lambda: self._update_tab_title(tab))
        self.tabs.setCurrentIndex(self.tabs.addTab(tab, tab.title()))
        if path:
            tab.load_file(path)
        tab.editor.setFocus()
        return tab

    def _update_tab_title(self, tab):
        index = self.tabs.indexOf(tab)
        if index >= 0:
            self.tabs.setTabText(index, tab.title())
            self.tabs.setTabToolTip(index, tab.file_path or '')

    def close_tab(self, index):
        tab = self.tabs.widget(index)
        if not isinstance(tab, SqlTab):
            return
        if tab.needs_saving():
            answer = QMessageBox.question(self, 'Close SQL Tab', f'Save the changes of "{tab.title().rstrip("*")}"?',
                                          QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                                          QMessageBox.Save)
            if answer == QMessageBox.Cancel or (answer == QMessageBox.Save and not tab.save_file()):
                return
        self.tabs.removeTab(index)
        tab.deleteLater()

    def execute_sql(self):
        tab = self.tabs.currentWidget()
        if isinstance(tab, SqlTab):
            tab.execute()

    def _after_sql(self, changed):
        if changed:
            self.refresh_schema()
        self.update_state()

    # ------------------------------------------------------------ window state

    def update_state(self):
        is_open = self.db is not None
        pending = is_open and self.db.in_transaction
        for action in (self.close_action, self.create_table_action, self.import_action, self.refresh_action):
            action.setEnabled(is_open)
        self.write_action.setEnabled(pending)
        self.revert_action.setEnabled(pending)
        in_sql_tab = isinstance(self.tabs.currentWidget(), SqlTab)
        self.execute_action.setEnabled(is_open and in_sql_tab)
        self.close_tab_action.setEnabled(in_sql_tab)
        self.pending_label.setVisible(pending)
        title = f'{self.app_name} v{self.version}'
        self.setWindowTitle(f'{os.path.basename(self.db.path)}[*] - {title}' if is_open else title)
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

    def _recent_files(self):
        value = self.settings.value('recent_files', [])
        if isinstance(value, str):  # QSettings returns a single string for one-element lists
            value = [value]
        return [str(path) for path in value or []]

    def _set_recent_files(self, files):
        self.settings.setValue('recent_files', files[:MAX_RECENT])

    def _fill_recent_menu(self):
        self.recent_menu.clear()
        files = self._recent_files()
        for number, path in enumerate(files, 1):
            add_menu_action(self.recent_menu, f'&{number % 10}  {path.replace("&", "&&")}',
                            lambda path=path: self.open_database(path))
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
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        for path in paths:
            if path.lower().endswith('.sql'):
                self.new_sql_tab(path)
        databases = [path for path in paths if not path.lower().endswith('.sql')]
        if databases:
            self.open_database(databases[0])

    def closeEvent(self, event):
        unsaved = [tab for tab in self._sql_tabs() if tab.needs_saving()]
        if unsaved and QMessageBox.question(
                self, 'Unsaved SQL', f'{len(unsaved)} SQL tab(s) have unsaved text.\nQuit anyway?') != QMessageBox.Yes:
            event.ignore()
            return
        if not self.close_database():
            event.ignore()
            return
        self._save_layout()
        event.accept()
