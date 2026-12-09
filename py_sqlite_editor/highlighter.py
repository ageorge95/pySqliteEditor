"""SQL syntax highlighting for QTextDocument based editors."""

import re

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

from py_sqlite_editor.theme import is_dark

KEYWORDS = frozenset("""
ABORT ACTION ADD AFTER ALL ALTER ALWAYS ANALYZE AND AS ASC ATTACH AUTOINCREMENT BEFORE BEGIN BETWEEN BY
CASCADE CASE CAST CHECK COLLATE COLUMN COMMIT CONFLICT CONSTRAINT CREATE CROSS CURRENT CURRENT_DATE
CURRENT_TIME CURRENT_TIMESTAMP DATABASE DEFAULT DEFERRABLE DEFERRED DELETE DESC DETACH DISTINCT DO DROP
EACH ELSE END ESCAPE EXCEPT EXCLUDE EXCLUSIVE EXISTS EXPLAIN FAIL FILTER FIRST FOLLOWING FOR FOREIGN FROM
FULL GENERATED GLOB GROUP GROUPS HAVING IF IGNORE IMMEDIATE IN INDEX INDEXED INITIALLY INNER INSERT
INSTEAD INTERSECT INTO IS ISNULL JOIN KEY LAST LEFT LIKE LIMIT MATCH MATERIALIZED NATURAL NO NOT NOTHING
NOTNULL NULL NULLS OF OFFSET ON OR ORDER OTHERS OUTER OVER PARTITION PLAN PRAGMA PRECEDING PRIMARY QUERY
RAISE RANGE RECURSIVE REFERENCES REGEXP REINDEX RELEASE RENAME REPLACE RESTRICT RETURNING RIGHT ROLLBACK
ROW ROWS SAVEPOINT SELECT SET STORED STRICT TABLE TEMP TEMPORARY THEN TIES TO TRANSACTION TRIGGER
UNBOUNDED UNION UNIQUE UPDATE USING VACUUM VALUES VIEW VIRTUAL WHEN WHERE WINDOW WITH WITHOUT
""".split())

TYPES = frozenset("""
ANY BIGINT BLOB BOOLEAN CHAR CLOB DATE DATETIME DECIMAL DOUBLE FLOAT INT INTEGER NUMERIC NVARCHAR REAL
SMALLINT TEXT TINYINT VARCHAR
""".split())

FUNCTIONS = frozenset("""
ABS AVG CHANGES CHAR COALESCE COUNT DATE DATETIME FORMAT GLOB GROUP_CONCAT HEX IFNULL IIF INSTR JSON
JSON_ARRAY JSON_EXTRACT JSON_OBJECT JULIANDAY LAG LAST_INSERT_ROWID LEAD LENGTH LIKE LOWER LTRIM MAX MIN
NULLIF PRINTF QUOTE RANDOM RANDOMBLOB RANK REPLACE ROUND ROW_NUMBER RTRIM STRFTIME SUBSTR SUBSTRING SUM
TIME TOTAL TOTAL_CHANGES TRIM TYPEOF UNHEX UNICODE UNIXEPOCH UPPER ZEROBLOB
""".split())

_TOKEN = re.compile(r"""
    (?P<comment>--.*)
  | (?P<block>/\*)
  | (?P<string>'(?:[^']|'')*'?)
  | (?P<identifier>"(?:[^"]|"")*"?|`[^`]*`?|\[[^\]]*\]?)
  | (?P<number>\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\b|\.\d+(?:[eE][-+]?\d+)?\b)
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
""", re.VERBOSE)

_LIGHT_COLORS = {'keyword': '#0033b3', 'type': '#7a3e9d', 'function': '#00627a', 'string': '#067d17',
                 'number': '#1750eb', 'comment': '#8c8c8c', 'identifier': '#871094'}
_DARK_COLORS = {'keyword': '#cf8e6d', 'type': '#c77dbb', 'function': '#56a8f5', 'string': '#6aab73',
                'number': '#2aacb8', 'comment': '#7a7e85', 'identifier': '#c77dbb'}

_IN_COMMENT = 1  # block state: inside an unfinished /* comment


class SqlHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.formats = {}
        self.update_formats()

    def update_formats(self):
        """Pick the colors for the current (light or dark) palette."""
        self.formats = {}
        for kind, color in (_DARK_COLORS if is_dark() else _LIGHT_COLORS).items():
            text_format = QTextCharFormat()
            text_format.setForeground(QColor(color))
            if kind == 'keyword':
                text_format.setFontWeight(QFont.Bold)
            if kind == 'comment':
                text_format.setFontItalic(True)
            self.formats[kind] = text_format
        self.rehighlight()

    def highlightBlock(self, text):
        position = 0
        self.setCurrentBlockState(0)
        if self.previousBlockState() == _IN_COMMENT:
            position = self._block_comment(text, 0, 0)
            if position < 0:
                return
        while True:
            match = _TOKEN.search(text, position)
            if not match:
                return
            kind = match.lastgroup
            if kind == 'block':
                position = self._block_comment(text, match.start(), match.end())
                if position < 0:
                    return
                continue
            if kind == 'word':
                kind = self._word_kind(match.group().upper(), text, match.end())
            if kind:
                self.setFormat(match.start(), match.end() - match.start(), self.formats[kind])
            position = match.end()

    def _block_comment(self, text, start, search_from):
        """Format a /* comment starting at start; return the position after it, or -1 if it continues."""
        end = text.find('*/', search_from)
        if end < 0:
            self.setFormat(start, len(text) - start, self.formats['comment'])
            self.setCurrentBlockState(_IN_COMMENT)
            return -1
        self.setFormat(start, end + 2 - start, self.formats['comment'])
        return end + 2

    @staticmethod
    def _word_kind(word, text, end):
        if word in KEYWORDS:
            return 'keyword'
        if word in TYPES:
            return 'type'
        if word in FUNCTIONS and text[end:].lstrip().startswith('('):
            return 'function'
        return None
