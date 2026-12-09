@echo off
REM VERSION=3
REM https://github.com/ageorge95/ag95_repo_base

TITLE pySqliteEditor
call activate.bat
python -m py_sqlite_editor.main %*
pause
