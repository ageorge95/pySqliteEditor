import os
import sqlite3

import pytest

from py_sqlite_editor import database as database_module
from py_sqlite_editor.database import (ColumnDef,
                                       Database,
                                       ExportCancelled,
                                       ExportRestarted,
                                       build_create_table_sql,
                                       coerce_value,
                                       column_affinity,
                                       detect_delimiter,
                                       export_database,
                                       infer_column_type,
                                       is_read_only,
                                       needs_transaction,
                                       quote_identifier,
                                       read_csv,
                                       split_statements,
                                       unique_column_names)


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / 'test.db'), create=True)
    database.connection.executescript("""
        CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', age INTEGER, note);
        INSERT INTO people (name, age) VALUES ('Ann', 31), ('Bob', 25), ('Cid', NULL);
        CREATE TABLE pairs (a TEXT, b INTEGER, value TEXT, PRIMARY KEY (a, b)) WITHOUT ROWID;
        INSERT INTO pairs VALUES ('x', 1, 'one'), ('x', 2, 'two');
        CREATE VIEW adults AS SELECT name FROM people WHERE age >= 18;
        CREATE INDEX people_name ON people (name);
    """)
    yield database
    database.close()


# ---------------------------------------------------------------- helpers


def test_quote_identifier():
    assert quote_identifier('my "table"') == '"my ""table"""'


@pytest.mark.parametrize('sql, expected', [
    ('SELECT 1', ['SELECT 1']),
    ('SELECT 1; SELECT 2;', ['SELECT 1;', 'SELECT 2;']),
    ("SELECT ';'; SELECT 2", ["SELECT ';';", 'SELECT 2']),
    ('SELECT 1; -- done', ['SELECT 1;']),
    ('-- only a comment\n;;', []),
    ('/* a; b */ SELECT 1;', ['/* a; b */ SELECT 1;']),
    ('CREATE TRIGGER t AFTER INSERT ON x BEGIN SELECT 1; SELECT 2; END; SELECT 3;',
     ['CREATE TRIGGER t AFTER INSERT ON x BEGIN SELECT 1; SELECT 2; END;', 'SELECT 3;']),
])
def test_split_statements(sql, expected):
    assert split_statements(sql) == expected


@pytest.mark.parametrize('statement, read_only, transaction', [
    ('select * from t', True, False),
    ('-- comment\n  SELECT 1', True, False),
    ('WITH x AS (SELECT 1) SELECT * FROM x', True, False),
    ('WITH x AS (SELECT 1) DELETE FROM t', False, True),
    ('UPDATE t SET a = 1', False, True),
    ('CREATE TABLE t (a)', False, True),
    ('PRAGMA foreign_keys = ON', False, False),
    ('VACUUM', False, False),
    ('BEGIN', False, False),
])
def test_statement_classification(statement, read_only, transaction):
    assert is_read_only(statement) == read_only
    assert needs_transaction(statement) == transaction


@pytest.mark.parametrize('declared, affinity', [
    ('INTEGER', 'INTEGER'), ('BIGINT', 'INTEGER'), ('VARCHAR(10)', 'TEXT'), ('', 'BLOB'),
    ('BLOB', 'BLOB'), ('DOUBLE', 'REAL'), ('DECIMAL(10,2)', 'NUMERIC'), ('BOOLEAN', 'NUMERIC'),
])
def test_column_affinity(declared, affinity):
    assert column_affinity(declared) == affinity


def test_coerce_value_converts_numbers_only_for_untyped_columns():
    assert coerce_value('42', '') == 42
    assert coerce_value('-1.5', '') == -1.5
    assert coerce_value('007', '') == '007'
    assert coerce_value('abc', '') == 'abc'
    assert coerce_value('42', 'TEXT') == '42'
    assert coerce_value('42', 'INTEGER') == '42'  # SQLite converts it through the affinity


def test_infer_column_type():
    assert infer_column_type(['1', '', '-3']) == 'INTEGER'
    assert infer_column_type(['1', '2.5']) == 'REAL'
    assert infer_column_type(['1', 'x']) == 'TEXT'
    assert infer_column_type(['007']) == 'TEXT'  # keep leading zeros
    assert infer_column_type(['', '']) == 'TEXT'


def test_unique_column_names():
    assert unique_column_names(['a', 'A', '', 'b'], 5) == ['a', 'A_2', 'column3', 'b', 'column5']


def test_build_create_table_sql():
    sql = build_create_table_sql('items', [
        ColumnDef('id', 'INTEGER', primary_key=True, autoincrement=True),
        ColumnDef('name', 'TEXT', not_null=True, unique=True, default="''"),
    ])
    assert sql == ('CREATE TABLE "items" (\n'
                   '    "id" INTEGER PRIMARY KEY AUTOINCREMENT,\n'
                   '    "name" TEXT NOT NULL UNIQUE DEFAULT \'\'\n'
                   ');')
    composite = build_create_table_sql('t', [ColumnDef('a', primary_key=True), ColumnDef('b', primary_key=True)])
    assert 'PRIMARY KEY ("a", "b")' in composite
    assert sqlite3.complete_statement(composite)


@pytest.mark.parametrize('table, columns, message', [
    ('', [ColumnDef('a')], 'table name'),
    ('t', [], 'at least one column'),
    ('t', [ColumnDef('a'), ColumnDef('A')], 'Duplicate'),
    ('t', [ColumnDef('id', 'TEXT', primary_key=True, autoincrement=True)], 'AUTOINCREMENT'),
])
def test_build_create_table_sql_validation(table, columns, message):
    with pytest.raises(ValueError, match=message):
        build_create_table_sql(table, columns)


@pytest.mark.parametrize('sample, delimiter', [
    ('a;b\n1;"x;y"\n2;z', ';'),
    ('a,b,c\n1,"2,5",3', ','),
    ('a\tb\n1,5\t2', '\t'),
    ('single\ncolumn', ','),
    ('', ','),
])
def test_detect_delimiter(sample, delimiter):
    assert detect_delimiter(sample) == delimiter


def test_read_csv(tmp_path):
    path = tmp_path / 'data.csv'
    path.write_bytes('\ufeffa;b\n1;"x;y"\n\n2;"line\nbreak"\n'.encode('utf-8'))
    assert read_csv(str(path)) == [['a', 'b'], ['1', 'x;y'], ['2', 'line\nbreak']]
    assert read_csv(str(path), limit=2) == [['a', 'b'], ['1', 'x;y']]


# ---------------------------------------------------------------- Database


def test_open_rejects_missing_and_invalid_files(tmp_path):
    with pytest.raises(FileNotFoundError):
        Database(str(tmp_path / 'missing.db'))
    not_a_database = tmp_path / 'text.db'
    not_a_database.write_text('hello, this is not a database' * 10)
    with pytest.raises(sqlite3.DatabaseError):
        Database(str(not_a_database))


def test_objects(db):
    objects = {(item.type, item.name) for item in db.objects()}
    assert objects == {('table', 'people'), ('table', 'pairs'), ('view', 'adults'), ('index', 'people_name')}


def test_table_info_keys(db):
    assert db.table_info('people').key == ['rowid']
    assert db.table_info('pairs').key == ['"a"', '"b"']
    view = db.table_info('adults')
    assert view.key == [] and not view.editable
    with pytest.raises(ValueError):
        db.table_info('nope')


def test_select_count_filter_and_order(db):
    info = db.table_info('people')
    assert db.count_rows(info) == 3
    assert db.count_rows(info, 'age > 26') == 1
    rows = db.select_rows(info, order=(1, True))  # name descending
    assert [row[2] for row in rows] == ['Cid', 'Bob', 'Ann']
    assert rows[0][0] == rows[0][1]  # rowid followed by the INTEGER PRIMARY KEY alias
    page = db.select_rows(info, limit=2, offset=1)
    assert [row[2] for row in page] == ['Bob', 'Cid']
    with pytest.raises(sqlite3.Error):
        db.count_rows(info, 'no_such_column = 1')


def test_edits_stay_pending_until_commit(db, tmp_path):
    info = db.table_info('people')
    assert not db.in_transaction
    row = db.update_cell(info, (1,), 1, 'Anna')
    assert row == (1, 1, 'Anna', 31, None)
    assert db.in_transaction
    db.rollback()
    assert db.select_rows(info, limit=1)[0][2] == 'Ann'

    db.update_cell(info, (1,), 1, 'Anna')
    db.commit()
    assert not db.in_transaction
    reopened = Database(db.path)
    assert reopened.connection.execute('SELECT name FROM people WHERE id = 1').fetchone() == ('Anna',)
    reopened.close()


def test_update_without_rowid_key_column(db):
    info = db.table_info('pairs')
    row = db.update_cell(info, ('x', 2), 1, '3')
    assert row == ('x', 3, 'x', 3, 'two')  # new key read back, INTEGER affinity applied


def test_failed_change_is_undone(db):
    info = db.table_info('people')
    with pytest.raises(sqlite3.IntegrityError):
        db.update_cell(info, (1,), 1, None)  # name is NOT NULL
    assert not db.in_transaction  # the transaction it started was rolled back

    db.update_cell(info, (2,), 1, 'Bobby')
    with pytest.raises(sqlite3.IntegrityError):
        db.update_cell(info, (1,), 1, None)
    assert db.in_transaction  # the earlier change is still pending
    assert db.select_rows(info, 'id = 2')[0][2] == 'Bobby'


def test_insert_and_delete_rows(db):
    info = db.table_info('people')
    row = db.insert_row(info)
    assert row == (4, 4, '', None, None)
    db.delete_rows(info, [(1,), (4,)])
    assert db.count_rows(info) == 2


def test_execute_statements(db):
    result = db.execute('SELECT name FROM people ORDER BY id')
    assert result.columns == ['name'] and result.rows == [('Ann',), ('Bob',), ('Cid',)]
    assert not db.in_transaction

    limited = db.execute('SELECT * FROM people', max_rows=2)
    assert len(limited.rows) == 2 and limited.truncated

    update = db.execute("UPDATE people SET age = age + 1 WHERE age IS NOT NULL")
    assert update.columns is None and update.rowcount == 2
    assert db.in_transaction

    with pytest.raises(sqlite3.OperationalError):
        db.execute('VACUUM')  # not possible with pending changes
    db.commit()
    db.execute('VACUUM')


def test_execute_error_rolls_back_its_own_transaction(db):
    with pytest.raises(sqlite3.Error):
        db.execute('INSERT INTO people (name) VALUES (NULL)')
    assert not db.in_transaction


def test_drop(db):
    db.drop('view', 'adults')
    assert ('view', 'adults') not in {(item.type, item.name) for item in db.objects()}
    db.rollback()
    with pytest.raises(ValueError):
        db.drop('column', 'x')


def test_import_csv_creates_a_table(db):
    rows = [['id', 'price', 'code', 'name'], ['1', '2.5', '007', 'a'], ['2', '', '010', '']]
    assert db.import_csv('products', rows) == 2
    info = db.table_info('products')
    assert [(column.name, column.type) for column in info.columns] == [
        ('id', 'INTEGER'), ('price', 'REAL'), ('code', 'TEXT'), ('name', 'TEXT')]
    assert db.connection.execute('SELECT * FROM products').fetchall() == [(1, 2.5, '007', 'a'), (2, None, '010', None)]


def test_import_csv_into_existing_table(db):
    assert db.import_csv('PEOPLE', [['age', 'name'], ['40', 'Dan']]) == 1  # matched by header names
    assert db.connection.execute("SELECT age FROM people WHERE name = 'Dan'").fetchone() == (40,)
    assert db.import_csv('people', [['9', 'Eve', '1', 'n']], header=False) == 1  # matched by position
    with pytest.raises(ValueError, match='columns'):
        db.import_csv('people', [['x', 'y']], header=False)
    with pytest.raises(ValueError, match='Row 2'):
        db.import_csv('new_table', [['a'], ['1', '2']])


def test_export_csv(db, tmp_path):
    path = tmp_path / 'out.csv'
    count = db.export_csv(str(path), db.table_info('people'), where='age IS NOT NULL', order=(2, False))
    assert count == 2
    assert path.read_text(encoding='utf-8').splitlines() == ['id,name,age,note', '2,Bob,25,', '1,Ann,31,']


# ---------------------------------------------------------------- read-only and export


def _make_database(path, rows=3, wal=False):
    connection = sqlite3.connect(path, isolation_level=None)
    if wal:
        connection.execute('PRAGMA journal_mode = WAL')
    connection.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, v BLOB)')
    connection.executemany('INSERT INTO t (v) VALUES (randomblob(1000))', [()] * rows)
    connection.close()
    return str(path)


def _row_count(path):
    connection = sqlite3.connect(path)
    try:
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        return connection.execute('SELECT count(*) FROM t').fetchone()[0]
    finally:
        connection.close()


@pytest.fixture
def small_steps(monkeypatch):
    """Copy two pages per backup step without pauses, so that small test databases take many steps."""
    monkeypatch.setattr(database_module, 'EXPORT_STEP_BYTES', 2 * 4096)
    monkeypatch.setattr(database_module, 'EXPORT_PAUSE', 0)


def test_open_read_only(tmp_path):
    path = _make_database(tmp_path / 'special #1 %20 ă.db')  # characters that need quoting in a URI
    database = Database(path, read_only=True)
    try:
        info = database.table_info('t')
        assert database.read_only and info.key == ['rowid'] and not info.editable
        assert database.count_rows(info) == 3
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            database.execute('DELETE FROM t')
        assert not database.in_transaction
    finally:
        database.close()


@pytest.mark.parametrize('wal', [False, True])
def test_export_database(tmp_path, wal):
    source = _make_database(tmp_path / 'source.db', rows=50, wal=wal)
    calls = []
    result = export_database(source, str(tmp_path / 'copy.db'), progress=lambda *args: calls.append(args))
    assert result.snapshot == wal  # automatic: one snapshot for WAL, step-wise otherwise
    assert result.restarts == 0 and result.size == os.path.getsize(tmp_path / 'copy.db')
    assert _row_count(str(tmp_path / 'copy.db')) == 50
    assert calls[-1][0] == calls[-1][1] > 0 and not calls[-1][2]
    assert sorted(os.listdir(tmp_path)) == sorted(['copy.db', 'source.db'] + (['source.db-shm', 'source.db-wal']
                                                                             if wal else []))


def test_export_contains_only_committed_data(tmp_path):
    source = _make_database(tmp_path / 'source.db')
    database = Database(source)
    database.execute('DELETE FROM t')  # pending, not written yet
    export_database(source, str(tmp_path / 'copy.db'))
    database.close()
    assert _row_count(str(tmp_path / 'copy.db')) == 3


def test_export_replaces_target_and_its_leftover_files(tmp_path):
    source = _make_database(tmp_path / 'source.db')
    target = _make_database(tmp_path / 'old.db', rows=10)
    (tmp_path / 'old.db-journal').write_bytes(b'stale')
    export_database(source, target)
    assert not os.path.exists(target + '-journal')
    assert _row_count(target) == 3


def test_export_rejects_bad_targets(tmp_path):
    source = _make_database(tmp_path / 'source.db')
    with pytest.raises(ValueError):
        export_database(source, str(tmp_path / '.' / 'source.db'))
    with pytest.raises(FileNotFoundError):
        export_database(str(tmp_path / 'missing.db'), str(tmp_path / 'copy.db'))
    (tmp_path / 'text.db').write_text('not a database' * 100)
    with pytest.raises(sqlite3.DatabaseError):
        export_database(str(tmp_path / 'text.db'), str(tmp_path / 'copy.db'))
    assert sorted(os.listdir(tmp_path)) == ['source.db', 'text.db']  # no temporary files left


def test_export_cancel_keeps_the_old_target(tmp_path, small_steps):
    source = _make_database(tmp_path / 'source.db', rows=50)
    target = _make_database(tmp_path / 'old.db', rows=10)

    def cancel(copied, total, waiting):
        raise ExportCancelled()

    with pytest.raises(ExportCancelled):
        export_database(source, target, progress=cancel)
    assert _row_count(target) == 10
    assert sorted(os.listdir(tmp_path)) == ['old.db', 'source.db']


def test_step_wise_export_restarts_when_another_connection_writes(tmp_path, small_steps):
    source = _make_database(tmp_path / 'source.db', rows=50)
    writer = sqlite3.connect(source, isolation_level=None)
    steps = []

    def write(copied, total, waiting):
        steps.append(copied)
        writer.execute('INSERT INTO t (v) VALUES (1)')

    with pytest.raises(ExportRestarted) as raised:
        export_database(source, str(tmp_path / 'copy.db'), snapshot=False, progress=write, max_restarts=2)
    assert raised.value.restarts == 2 and raised.value.estimate > 0
    assert steps == [2, 2]  # every write makes SQLite start over; noticed right away
    assert not os.path.exists(tmp_path / 'copy.db')

    # A snapshot of a WAL database is not disturbed: it copies the rows committed when it started.
    writer.execute('PRAGMA journal_mode = WAL')
    expected = writer.execute('SELECT count(*) FROM t').fetchone()[0]
    result = export_database(source, str(tmp_path / 'copy.db'), progress=write)
    writer.close()
    assert result.snapshot and result.restarts == 0
    assert _row_count(str(tmp_path / 'copy.db')) == expected


def test_export_waits_for_a_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(database_module, 'EXPORT_BUSY_TIMEOUT', 0.01)
    source = _make_database(tmp_path / 'source.db')
    writer = sqlite3.connect(source, isolation_level=None)
    writer.execute('BEGIN EXCLUSIVE')
    writer.execute('INSERT INTO t (v) VALUES (1)')
    waits = []

    def progress(copied, total, waiting):
        if waiting:
            waits.append(total)
            writer.execute('COMMIT')  # the other program finishes its transaction

    export_database(source, str(tmp_path / 'copy.db'), progress=progress)
    writer.close()
    assert waits == [0]
    assert _row_count(str(tmp_path / 'copy.db')) == 4
