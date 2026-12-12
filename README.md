# pySqliteEditor

A simple, modern SQLite editor written in Python with PySide6.

## Features

- **Databases**: create or open a database from the File menu, the recent files
  list, by dropping the file on the window, or by passing its path on the command
  line (`START.bat my.db`).
- **Open Read-Only** (Ctrl+Shift+O, or hold Shift while choosing a recent file or
  dropping a file): for databases that other programs are using. Nothing is
  written to the file and no write lock is ever taken. Recent files remember how
  they were opened.
- **Export Database** (File menu): saves a consistent copy of the open database to
  another file in the background, without disturbing other programs that use it;
  see [Databases used by other programs](#databases-used-by-other-programs).
- **Schema tree**: tables, views, indexes and triggers with their columns
  (type, PK, NOT NULL, default). The SQL of the selected object is shown below the
  tree. Right-click for browse, CSV export/import, copy name / CREATE statement
  and drop.
- **Browse Data**: rows are loaded page by page while scrolling, so large tables
  open instantly.
  - click a column header to sort (a third click removes the sorting)
  - filter with an SQL condition, e.g. `price > 10 AND name LIKE 'A%'`
  - edit cells in place (double-click, F2 or just type; multi-line text gets a
    text box), *Set to NULL*, add and delete rows
  - `NULL` and BLOB values are shown in grey; views are read-only
  - Ctrl+C copies the selected cells (pastes into spreadsheets)
  - export the rows matching the filter, in the shown order, to CSV
- **Execute SQL** tab: syntax highlighting; Ctrl+Enter or F5 runs all
  statements or only the selected text; the result of the last query is shown in
  a sortable grid (first 100,000 rows) and a log lists the affected rows, timing
  and errors. The result can be exported to CSV.
- **Create Table** dialog with a live preview of the `CREATE TABLE` statement.
- **Import CSV** into a new table (column types are guessed: INTEGER, REAL or
  TEXT; values with leading zeros stay text) or into an existing one (columns
  matched by header name, otherwise by position). The delimiter is detected
  automatically.
- **Light, dark or system theme** (View > Theme), remembered between runs
  together with the window layout and the recent files.

## How changes are saved

All changes (cell edits, added/deleted rows, imports, created/dropped objects and
SQL statements) go into one pending transaction. The window title shows a `*` and
the status bar shows *Uncommitted changes* until you either

- **Write Changes** (Ctrl+S): save everything to the file, or
- **Revert Changes**: discard everything since the last write.

Closing the database or the application asks what to do with pending changes.

A few statements are executed exactly as typed and are not part of the pending
transaction: `PRAGMA` (applies immediately), `BEGIN` / `COMMIT` / `ROLLBACK` /
`SAVEPOINT` / `RELEASE` (manage the transaction yourself), and `VACUUM`, `ATTACH`
and `DETACH` (SQLite refuses these while changes are pending, so write them
first). Foreign key constraints are enforced (`PRAGMA foreign_keys = ON`).

## Databases used by other programs

- **Open them read-only.** While changes are pending (see above), this app holds
  the database's write lock and other programs cannot write until you write or
  revert them, even in WAL mode. A database opened read-only never takes that lock.
  SQLite may leave empty `-wal` / `-shm` files next to a WAL database opened
  read-only; they are harmless.
- **Export Database** copies through its own read-only connection with SQLite's
  backup API (never a plain file copy, which can catch a half-written state), so:
  - it contains only data that is already written to the file; changes pending in
    this app are not included (you are reminded when there are some);
  - the window stays usable, the status bar shows the progress, and *Cancel*
    stops it; the copy goes to a temporary file that replaces the target only when
    it is complete;
  - **WAL databases** (`PRAGMA journal_mode` = `wal`) are copied from one
    snapshot; other programs keep reading and writing meanwhile;
  - **other databases** (rollback journal) are copied a few MB at a time and the
    lock is released between the steps, so other programs can still write. When
    one does, SQLite starts the copy over. If that happens repeatedly, you can
    keep trying or copy it in one go, which takes the estimated time shown and
    makes other programs wait (or report *database is locked*) until it is done.
- Long queries and the row count of large tables also read under a lock, so on a
  rollback-journal database they briefly delay other programs' writes.

## Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| Ctrl+N / Ctrl+O | New / open database |
| Ctrl+Shift+O | Open a database read-only |
| Ctrl+S | Write changes |
| Ctrl+R | Refresh the schema and the shown table |
| Ctrl+Enter, F5 | Execute the SQL (or the selected part) in the *Execute SQL* tab |
| F2, double-click | Edit the current cell |
| Ctrl+C | Copy the selected cells |
| Ctrl+Q | Exit |

## Installation

The environment is managed with [uv](https://docs.astral.sh/uv/) by the scripts
in `_install_templates/` (if uv is missing, it is installed into `~/.local/bin`;
PATH is not changed). The Python version does not have to be installed: uv
downloads one in the allowed range (`PYTHON_VERSION` in the scripts) when needed.

- Windows: `powershell -ExecutionPolicy Bypass -File _install_templates\install.ps1`
- Linux/macOS: `./_install_templates/install.sh`
- Another Python version for one run: `install.ps1 -Python 3.11` / `install.sh --python 3.11`

Update the environment later with `_install_templates\update.ps1` or
`_install_templates/update.sh`. Package indexes are configured in
`_install_templates/pip.ini`.

## Starting

- Windows: `START.bat` (optionally followed by a database path)
- Any platform, inside the virtual environment: `python -m py_sqlite_editor.main [database]`

## Building

This project is distributed as an executable only; no Python package or wheel is built.

- Executable (PyInstaller, one folder): `BUILD_release.bat` (Windows) or
  `./BUILD_release.sh` (Linux); the output goes to `dist\main\`.

The version is read from `py_sqlite_editor/version.txt` and the dependencies
from `requirements.txt`.

## Tests

The database layer (`py_sqlite_editor/database.py`) has no Qt dependency and is
covered by tests in `tests/`. Inside the virtual environment:

```
python -m pip install -r requirements-dev.txt
python -m pytest
```

## Project layout

| File | Purpose |
| --- | --- |
| `py_sqlite_editor/main.py` | Entry point; also makes sure the Windows taskbar icon shows up |
| `py_sqlite_editor/main_window.py` | Main window: menus, schema tree, tabs, settings |
| `py_sqlite_editor/browse_tab.py` | *Browse Data* tab |
| `py_sqlite_editor/sql_tab.py` | *Execute SQL* tab |
| `py_sqlite_editor/dialogs.py` | *Create Table* and *Import CSV* dialogs |
| `py_sqlite_editor/export.py` | *Export Database* in a background thread, progress in the status bar |
| `py_sqlite_editor/models.py` | Qt table models (lazy loaded table data, query results) |
| `py_sqlite_editor/widgets.py` | Shared widgets: data grid, SQL editor, helpers |
| `py_sqlite_editor/highlighter.py` | SQL syntax highlighting |
| `py_sqlite_editor/theme.py` | Light / dark palettes |
| `py_sqlite_editor/database.py` | All SQLite access (no Qt) |
| `tests/` | pytest tests of `database.py` |

## Based on ag95_repo_base

The build, start and install files come from
[ag95_repo_base](https://github.com/ageorge95/ag95_repo_base). Files taken from it
start with a `VERSION=` line and the template URL, so you can see which template
version they are based on.
