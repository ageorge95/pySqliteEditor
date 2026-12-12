"""SQLite access layer used by the GUI.

It has no Qt dependency, so it can be tested on its own. All changes go into
one pending transaction that is written with commit() or dropped with
rollback().
"""

import csv
import itertools
import os
import re
import sqlite3
import tempfile
import time
import urllib.parse
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass

# 'UPDATE/INSERT ... RETURNING' (SQLite 3.35+) lets the grid read back an edited row in one step.
SUPPORTS_RETURNING = sqlite3.sqlite_version_info >= (3, 35, 0)
MAX_RESULT_ROWS = 100_000
COLUMN_TYPES = ('INTEGER', 'TEXT', 'REAL', 'NUMERIC', 'BLOB')
CSV_DELIMITERS = (',', ';', '\t', '|')
OBJECT_TYPES = ('table', 'view', 'index', 'trigger')
DATABASE_SUFFIXES = ('-journal', '-wal', '-shm')  # files SQLite keeps next to a database

EXPORT_STEP_BYTES = 4 << 20  # copied per backup step
EXPORT_PAUSE = 0.01  # seconds between the steps of a step-wise export, so that other programs can write
EXPORT_MAX_RESTARTS = 3
EXPORT_BUSY_TIMEOUT = 0.5  # seconds to wait for another program's lock before reporting 'waiting'
_BUSY_CODES = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)

_READ_KEYWORDS = frozenset({'SELECT', 'VALUES', 'EXPLAIN'})
# Statements that manage transactions themselves or cannot run inside one.
_NO_TRANSACTION_KEYWORDS = frozenset({'PRAGMA', 'BEGIN', 'COMMIT', 'END', 'ROLLBACK', 'SAVEPOINT',
                                      'RELEASE', 'VACUUM', 'ATTACH', 'DETACH'})
_WRITE_WORDS = re.compile(r'\b(INSERT|UPDATE|DELETE|REPLACE)\b', re.IGNORECASE)
_LEADING_COMMENTS = re.compile(r'(\s+|--[^\n]*|/\*.*?(\*/|$))*', re.DOTALL)
_COMMENTS = re.compile(r'--[^\n]*|/\*.*?(\*/|$)', re.DOTALL)
_INTEGER = re.compile(r'[-+]?(0|[1-9]\d*)')
_REAL = re.compile(r'[-+]?(\d+\.\d*|\.\d+|\d+(?=[eE]))([eE][-+]?\d+)?')
_SAVEPOINT = 'py_sqlite_editor'


@dataclass
class SchemaObject:
    type: str
    name: str
    table: str
    sql: str


@dataclass
class Column:
    name: str
    type: str = ''
    not_null: bool = False
    default: str | None = None
    pk: int = 0
    hidden: int = 0  # pragma table_xinfo: 2 / 3 = generated column

    @property
    def generated(self):
        return self.hidden in (2, 3)

    def describe(self):
        parts = [self.type] if self.type else []
        if self.pk:
            parts.append('PK')
        if self.not_null:
            parts.append('NOT NULL')
        if self.generated:
            parts.append('GENERATED')
        if self.default is not None:
            parts.append(f'DEFAULT {self.default}')
        return ' '.join(parts)


@dataclass
class TableInfo:
    name: str
    type: str  # 'table' or 'view'
    columns: list
    key: list  # SQL expressions that identify a row; empty = read-only
    read_only: bool = False  # the database was opened read-only

    @property
    def editable(self):
        return bool(self.key) and not self.read_only


@dataclass
class StatementResult:
    columns: list | None  # None when the statement returns no rows
    rows: list
    truncated: bool
    rowcount: int
    elapsed: float


@dataclass
class ColumnDef:
    name: str
    type: str = ''
    primary_key: bool = False
    autoincrement: bool = False
    not_null: bool = False
    unique: bool = False
    default: str = ''


@dataclass
class ExportResult:
    size: int  # bytes
    snapshot: bool  # True: copied inside one read transaction
    restarts: int  # times a step-wise copy started over
    elapsed: float


class ExportCancelled(Exception):
    """Raised by a progress callback to stop export_database()."""


class ExportRestarted(Exception):
    """A step-wise export started over too often because other programs kept changing the database."""

    def __init__(self, restarts, estimate):
        super().__init__(f'The database was changed {restarts} times during the copy.')
        self.restarts = restarts
        self.estimate = estimate  # seconds a copy in one go would take, or None


def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def sqlite_uri(path, **parameters):
    """file: URI of path (also for Windows drive and UNC paths), see https://sqlite.org/uri.html."""
    path = os.path.abspath(path).replace(os.sep, '/')
    if not path.startswith('/'):
        path = '/' + path  # C:/x.db -> /C:/x.db
    query = urllib.parse.urlencode(parameters)
    return 'file://' + urllib.parse.quote(path, safe='/:') + (f'?{query}' if query else '')


def split_statements(sql):
    """Split an SQL script into single statements.

    sqlite3.complete_statement() knows about strings, comments and trigger
    bodies, so a ';' only ends a statement when the text before it is complete.
    """
    statements = []
    start = 0
    end = sql.find(';')
    while end != -1:
        if sqlite3.complete_statement(sql[start:end + 1]):
            _append_statement(statements, sql[start:end + 1])
            start = end + 1
        end = sql.find(';', end + 1)
    _append_statement(statements, sql[start:])
    return statements


def _append_statement(statements, chunk):
    if _COMMENTS.sub('', chunk).strip(' \t\r\n;'):
        statements.append(chunk.strip())


def first_keyword(statement):
    rest = statement[_LEADING_COMMENTS.match(statement).end():]
    match = re.match(r'[A-Za-z]+', rest)
    return match.group().upper() if match else ''


def is_read_only(statement):
    keyword = first_keyword(statement)
    if keyword == 'WITH':
        return not _WRITE_WORDS.search(statement)
    return keyword in _READ_KEYWORDS


def needs_transaction(statement):
    keyword = first_keyword(statement)
    return bool(keyword) and keyword not in _NO_TRANSACTION_KEYWORDS and not is_read_only(statement)


def column_affinity(declared_type):
    """Type affinity of a declared column type, see https://sqlite.org/datatype3.html."""
    upper = (declared_type or '').upper()
    if 'INT' in upper:
        return 'INTEGER'
    if any(word in upper for word in ('CHAR', 'CLOB', 'TEXT')):
        return 'TEXT'
    if 'BLOB' in upper or not upper:
        return 'BLOB'
    if any(word in upper for word in ('REAL', 'FLOA', 'DOUB')):
        return 'REAL'
    return 'NUMERIC'


def coerce_value(text, declared_type):
    """Convert text typed in the grid to the value to store.

    Typed columns convert text themselves through their affinity. Columns
    without a type would keep numbers as text, so numbers are converted here.
    """
    if column_affinity(declared_type) == 'BLOB':
        if _INTEGER.fullmatch(text) and -2 ** 63 <= int(text) < 2 ** 63:
            return int(text)
        if _REAL.fullmatch(text):
            return float(text)
    return text


def infer_column_type(values):
    """Column type for imported text values: INTEGER, REAL or TEXT (empty values are ignored)."""
    kind = None
    for value in values:
        if not value:
            continue
        if _INTEGER.fullmatch(value):
            kind = kind or 'INTEGER'
        elif _REAL.fullmatch(value):
            kind = 'REAL'
        else:
            return 'TEXT'
    return kind or 'TEXT'


def unique_column_names(names, count):
    """Return count non-empty, case-insensitively unique column names based on names."""
    result, seen = [], set()
    for index in range(count):
        base = (names[index].strip() if index < len(names) else '') or f'column{index + 1}'
        name, suffix = base, 2
        while name.lower() in seen:
            name, suffix = f'{base}_{suffix}', suffix + 1
        seen.add(name.lower())
        result.append(name)
    return result


def build_create_table_sql(table, columns):
    """Build a CREATE TABLE statement from ColumnDef items; raise ValueError when they are invalid."""
    table = table.strip()
    if not table:
        raise ValueError('Enter a table name.')
    if not columns:
        raise ValueError('Add at least one column.')
    names = [column.name.strip() for column in columns]
    if not all(names):
        raise ValueError('Every column needs a name.')
    lowered = [name.lower() for name in names]
    for name in names:
        if lowered.count(name.lower()) > 1:
            raise ValueError(f'Duplicate column name: {name}')
    primary = [name for name, column in zip(names, columns) if column.primary_key]
    for column in columns:
        if column.autoincrement and (not column.primary_key or len(primary) != 1
                                     or column.type.strip().upper() != 'INTEGER'):
            raise ValueError('AUTOINCREMENT needs a single INTEGER primary key column.')

    lines = []
    for name, column in zip(names, columns):
        parts = [quote_identifier(name)]
        if column.type.strip():
            parts.append(column.type.strip())
        if column.primary_key and len(primary) == 1:
            parts.append('PRIMARY KEY AUTOINCREMENT' if column.autoincrement else 'PRIMARY KEY')
        if column.not_null:
            parts.append('NOT NULL')
        if column.unique:
            parts.append('UNIQUE')
        if column.default.strip():
            parts.append(f'DEFAULT {column.default.strip()}')
        lines.append(' '.join(parts))
    if len(primary) > 1:
        lines.append('PRIMARY KEY (' + ', '.join(quote_identifier(name) for name in primary) + ')')
    body = ',\n'.join(f'    {line}' for line in lines)
    return f'CREATE TABLE {quote_identifier(table)} (\n{body}\n);'


def detect_delimiter(sample):
    """Pick the delimiter that splits most lines into the same number (> 1) of fields."""
    lines = [line for line in sample.splitlines()[:50] if line.strip()]

    def score(delimiter):
        counts = [len(row) for row in csv.reader(lines, delimiter=delimiter)]
        common = max(set(counts), key=counts.count, default=1)
        return (counts.count(common) if common > 1 else 0), common

    return max(CSV_DELIMITERS, key=score)  # ties keep the first one, so ',' is the default


def read_csv(path, delimiter=None, encoding='utf-8-sig', limit=None):
    """Read a CSV file into a list of rows (lists of strings), skipping blank lines.

    delimiter=None detects it from the start of the file.
    """
    with open(path, newline='', encoding=encoding) as file:
        if delimiter is None:
            delimiter = detect_delimiter(file.read(65536))
            file.seek(0)
        rows = (row for row in csv.reader(file, delimiter=delimiter) if row)
        return list(itertools.islice(rows, limit))


def _csv_value(value):
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.hex()
    return value


def write_csv(path, columns, rows):
    """Write a header and rows to a CSV file (NULL as empty, BLOB as hex); return the row count."""
    count = 0
    with open(path, 'w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_csv_value(value) for value in row])
            count += 1
    return count


def _decode_text(data):
    # Show text that is not valid UTF-8 instead of failing the whole query.
    return data.decode('utf-8', errors='replace')


class Database:
    def __init__(self, path, create=False, read_only=False):
        """Open path; read_only never writes to the file nor takes a write lock on it."""
        if not create and not os.path.isfile(path):
            raise FileNotFoundError(f'File not found: {path}')
        self.path = os.path.abspath(path)
        self.read_only = read_only
        # isolation_level=None: no implicit transactions, they are managed explicitly below.
        if read_only:
            self.connection = sqlite3.connect(sqlite_uri(self.path, mode='ro'), uri=True, isolation_level=None)
        else:
            self.connection = sqlite3.connect(self.path, isolation_level=None)
        self.connection.text_factory = _decode_text
        try:
            self.connection.execute('SELECT count(*) FROM sqlite_master').fetchone()
            self.connection.execute('PRAGMA foreign_keys = ON')
        except sqlite3.Error:
            self.connection.close()
            raise

    def close(self):
        """Close the connection; pending changes are discarded."""
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    # ---------------------------------------------------------------- transactions

    @property
    def in_transaction(self):
        return self.connection.in_transaction

    def commit(self):
        if self.connection.in_transaction:
            self.connection.execute('COMMIT')

    def rollback(self):
        if self.connection.in_transaction:
            self.connection.execute('ROLLBACK')

    @contextmanager
    def _write(self):
        """Run a change inside the pending transaction (started when needed); undo it on error."""
        started = not self.connection.in_transaction
        self.connection.execute('BEGIN' if started else f'SAVEPOINT {_SAVEPOINT}')
        try:
            yield self.connection
        except BaseException:
            if self.connection.in_transaction:
                if started:
                    self.connection.execute('ROLLBACK')
                else:
                    self.connection.execute(f'ROLLBACK TO {_SAVEPOINT}')
                    self.connection.execute(f'RELEASE {_SAVEPOINT}')
            raise
        if not started:
            self.connection.execute(f'RELEASE {_SAVEPOINT}')

    def execute_write(self, sql, parameters=()):
        """Execute one changing statement (e.g. CREATE TABLE) in the pending transaction."""
        with self._write() as connection:
            connection.execute(sql, parameters)

    def execute(self, statement, max_rows=MAX_RESULT_ROWS):
        """Execute one statement typed by the user; changes go into the pending transaction."""
        with self._write() if needs_transaction(statement) else nullcontext():
            started = time.perf_counter()
            cursor = self.connection.execute(statement)
            try:
                if cursor.description is None:
                    return StatementResult(None, [], False, cursor.rowcount, time.perf_counter() - started)
                columns = [description[0] for description in cursor.description]
                rows = cursor.fetchmany(max_rows + 1)
                elapsed = time.perf_counter() - started
                return StatementResult(columns, rows[:max_rows], len(rows) > max_rows, len(rows[:max_rows]), elapsed)
            finally:
                cursor.close()

    # ---------------------------------------------------------------- schema

    def objects(self):
        rows = self.connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view', 'index', 'trigger') AND sql IS NOT NULL "
            "ORDER BY name COLLATE NOCASE").fetchall()
        return [SchemaObject(*row) for row in rows]

    def columns(self, name):
        rows = self.connection.execute(
            'SELECT name, type, "notnull", dflt_value, pk, hidden FROM pragma_table_xinfo(?)', (name,)).fetchall()
        # hidden = 1: hidden column of a virtual table, not returned by 'SELECT *'
        return [Column(name, type or '', bool(not_null), default, pk, hidden)
                for name, type, not_null, default, pk, hidden in rows if hidden != 1]

    def table_info(self, name):
        row = self.connection.execute(
            "SELECT type FROM sqlite_master WHERE name = ? AND type IN ('table', 'view')", (name,)).fetchone()
        if row is None:
            raise ValueError(f'No table or view named "{name}".')
        columns = self.columns(name)
        key = self._row_key(name, columns) if row[0] == 'table' else []
        return TableInfo(name, row[0], columns, key, self.read_only)

    def _row_key(self, table, columns):
        """rowid (or an unused alias of it), else the primary key of a WITHOUT ROWID table."""
        names = {column.name.lower() for column in columns}
        alias = next((alias for alias in ('rowid', '_rowid_', 'oid') if alias not in names), None)
        if alias:
            try:
                self.connection.execute(f'SELECT {alias} FROM {quote_identifier(table)} LIMIT 0').fetchall()
                return [alias]
            except sqlite3.Error:
                pass
        primary = sorted((column for column in columns if column.pk), key=lambda column: column.pk)
        return [quote_identifier(column.name) for column in primary]

    def drop(self, object_type, name):
        if object_type not in OBJECT_TYPES:
            raise ValueError(f'Cannot drop a {object_type}.')
        self.execute_write(f'DROP {object_type.upper()} {quote_identifier(name)}')

    # ---------------------------------------------------------------- table data

    @staticmethod
    def _row_columns(info, data_only=False):
        columns = [quote_identifier(column.name) for column in info.columns]
        return ', '.join(columns if data_only else info.key + columns)

    @staticmethod
    def _where(where):
        # The newlines keep a trailing '--' comment from swallowing the closing parenthesis.
        return f' WHERE (\n{where}\n)' if where.strip() else ''

    def _select_sql(self, info, where='', order=None, data_only=False):
        sql = f'SELECT {self._row_columns(info, data_only)} FROM {quote_identifier(info.name)}{self._where(where)}'
        terms = []
        if order is not None:
            column, descending = order
            position = column + 1 + (0 if data_only else len(info.key))
            terms.append(f'{position} {"DESC" if descending else "ASC"}')
        terms += info.key
        if terms:
            sql += ' ORDER BY ' + ', '.join(terms)
        return sql

    def select_rows(self, info, where='', order=None, limit=-1, offset=0):
        """Rows as tuples: the key values (info.key) followed by the column values."""
        sql = self._select_sql(info, where, order) + ' LIMIT ? OFFSET ?'
        return self.connection.execute(sql, (limit, offset)).fetchall()

    def count_rows(self, info, where=''):
        sql = f'SELECT COUNT(*) FROM {quote_identifier(info.name)}{self._where(where)}'
        return self.connection.execute(sql).fetchone()[0]

    def _key_condition(self, info):
        return ' AND '.join(f'{key} = ?' for key in info.key)

    def update_cell(self, info, key_values, column, value):
        """Set one cell; return the updated row (key + values), or None if it cannot be read back."""
        sql = (f'UPDATE {quote_identifier(info.name)} SET {quote_identifier(info.columns[column].name)} = ? '
               f'WHERE {self._key_condition(info)}')
        if SUPPORTS_RETURNING:
            sql += f' RETURNING {self._row_columns(info)}'
        with self._write() as connection:
            rows = connection.execute(sql, (value, *key_values)).fetchall()
        return rows[0] if rows else None

    def insert_row(self, info):
        """Insert a row with default values; return it (key + values), or None if it cannot be read back."""
        sql = f'INSERT INTO {quote_identifier(info.name)} DEFAULT VALUES'
        if SUPPORTS_RETURNING:
            sql += f' RETURNING {self._row_columns(info)}'
        with self._write() as connection:
            rows = connection.execute(sql).fetchall()
        return rows[0] if rows else None

    def delete_rows(self, info, keys):
        sql = f'DELETE FROM {quote_identifier(info.name)} WHERE {self._key_condition(info)}'
        with self._write() as connection:
            connection.executemany(sql, keys)

    # ---------------------------------------------------------------- CSV

    def export_csv(self, path, info, where='', order=None):
        cursor = self.connection.execute(self._select_sql(info, where, order, data_only=True))
        try:
            return write_csv(path, [column.name for column in info.columns], cursor)
        finally:
            cursor.close()

    def import_csv(self, table, rows, header=True, empty_as_null=True):
        """Import CSV rows into table and return the number of imported rows.

        A missing table is created with column types guessed from the data. For
        an existing table the columns are matched by the header names when they
        all exist, otherwise by position.
        """
        if not rows or (header and len(rows) < 2):
            raise ValueError('The CSV file has no data rows.')
        names = rows[0] if header else []
        data = rows[1:] if header else rows
        width = len(names) if header else max(len(row) for row in rows)

        create_sql = None
        existing = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ? COLLATE NOCASE", (table,)).fetchone()
        if existing:
            table = existing[0]
            table_columns = [column.name for column in self.columns(table) if not column.generated]
            lookup = {name.lower(): name for name in table_columns}
            if header and all(name.strip().lower() in lookup for name in names):
                targets = [lookup[name.strip().lower()] for name in names]
            elif width == len(table_columns):
                targets = table_columns
            else:
                raise ValueError(f'The CSV file has {width} columns but table "{table}" has {len(table_columns)}.')
        else:
            targets = unique_column_names(names, width)
            definitions = [ColumnDef(name, infer_column_type(row[index] for row in data if index < len(row)))
                           for index, name in enumerate(targets)]
            create_sql = build_create_table_sql(table, definitions)

        values = []
        for number, row in enumerate(data, 2 if header else 1):
            if len(row) > width:
                raise ValueError(f'Row {number} has {len(row)} fields, expected {width}.')
            row = row + [''] * (width - len(row))
            values.append([None if empty_as_null and value == '' else value for value in row])

        insert_sql = (f'INSERT INTO {quote_identifier(table)} ({", ".join(map(quote_identifier, targets))}) '
                      f'VALUES ({", ".join("?" * width)})')
        with self._write() as connection:
            if create_sql:
                connection.execute(create_sql)
            connection.executemany(insert_sql, values)
        return len(values)


# ---------------------------------------------------------------- export


def export_database(source, target, snapshot=None, progress=None, max_restarts=EXPORT_MAX_RESTARTS):
    """Copy the database file source to target with SQLite's backup API; return an ExportResult.

    Only committed data is copied: source is read through its own read-only connection, which
    never writes to the file nor takes a write lock on it. The copy is made in a temporary file in
    the target folder, which replaces target only when it is complete.

    snapshot=True copies everything inside one read transaction. Other programs can keep writing
    to a WAL database meanwhile, but in rollback-journal mode they have to wait until it is done.
    snapshot=False copies a few MB per step and releases the lock between the steps, so other
    programs can write; SQLite starts the copy over whenever one does, and ExportRestarted is
    raised after max_restarts restarts. snapshot=None picks True for WAL databases, else False.

    progress(copied_pages, total_pages, waiting) is called after every step; waiting is True while
    another program's lock blocks the copy. An exception raised by it (ExportCancelled) stops the export.
    """
    source, target = os.path.abspath(source), os.path.abspath(target)
    if not os.path.isfile(source):
        raise FileNotFoundError(f'File not found: {source}')
    if (os.path.normcase(source) == os.path.normcase(target)
            or (os.path.exists(target) and os.path.samefile(source, target))):
        raise ValueError('The copy cannot replace the database itself.')
    report = progress or (lambda copied, total, waiting: None)
    started = time.perf_counter()
    handle, temp = tempfile.mkstemp('.tmp', os.path.basename(target) + '.', os.path.dirname(target))
    os.close(handle)
    try:
        source_connection = sqlite3.connect(sqlite_uri(source, mode='ro'), uri=True, isolation_level=None,
                                            timeout=EXPORT_BUSY_TIMEOUT)
        try:
            target_connection = sqlite3.connect(temp, isolation_level=None)
            try:
                target_connection.execute('PRAGMA journal_mode = OFF')  # an incomplete copy is deleted anyway
                snapshot, restarts = _backup(source_connection, target_connection, snapshot, report, max_restarts)
            finally:
                target_connection.close()
        finally:
            source_connection.close()
        # Files left by an old database at target would be applied to the copy and corrupt it.
        for suffix in DATABASE_SUFFIXES:
            if os.path.exists(target + suffix):
                os.remove(target + suffix)
        os.replace(temp, target)
    except BaseException:
        for path in (temp, *(temp + suffix for suffix in DATABASE_SUFFIXES)):
            with suppress(OSError):
                os.remove(path)
        raise
    return ExportResult(os.path.getsize(target), snapshot, restarts, time.perf_counter() - started)


def _backup(source, target, snapshot, report, max_restarts):
    """The copy of export_database(); return (snapshot, restarts)."""
    _query(source, 'SELECT count(*) FROM sqlite_master', report)  # fails here for files that are not databases
    if snapshot is None:
        snapshot = _query(source, 'PRAGMA journal_mode', report).lower() == 'wal'
    page_size = _query(source, 'PRAGMA page_size', report)
    if snapshot:
        # The backup uses this read transaction for all steps instead of one per step.
        source.execute('BEGIN')
        _query(source, 'SELECT count(*) FROM sqlite_master', report)
    restarts, last_copied, pages_copied, copy_time = 0, 0, 0, 0.0
    step_started = time.perf_counter()

    def on_step(status, remaining, total):
        nonlocal restarts, last_copied, pages_copied, copy_time, step_started
        copied = total - remaining  # pages copied since the copy started (over)
        if status in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE):
            # Every successful step copies pages, so no progress means SQLite started over
            # because another connection changed the database.
            if status == sqlite3.SQLITE_OK and copied <= last_copied:
                restarts += 1
                last_copied = 0
            pages_copied += copied - last_copied
            copy_time += time.perf_counter() - step_started
            last_copied = copied
            if restarts >= max_restarts:
                raise ExportRestarted(restarts, total * copy_time / pages_copied if pages_copied else None)
        report(copied, total, status in _BUSY_CODES)
        if not snapshot and status == sqlite3.SQLITE_OK:
            time.sleep(EXPORT_PAUSE)
        step_started = time.perf_counter()

    # sleep: pause before retrying a step that another program's lock blocked
    source.backup(target, pages=max(1, EXPORT_STEP_BYTES // page_size), progress=on_step, sleep=0.05)
    return snapshot, restarts


def _query(connection, sql, report):
    """First value of the result of sql; retried (reporting the wait) while another program's lock blocks it."""
    while True:
        try:
            return connection.execute(sql).fetchall()[0][0]
        except sqlite3.OperationalError as error:
            # The extended codes (e.g. SQLITE_BUSY_RECOVERY) keep the primary code in the low byte.
            if ((getattr(error, 'sqlite_errorcode', None) or 0) & 0xFF) not in _BUSY_CODES:
                raise
        report(0, 0, True)
