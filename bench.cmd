@echo off
rem bench on Windows: finds Python and hands the whole command line to the file "bench" beside this one.
rem Windows' own "python", where Python is not installed, is a link to the Store and fails the check below.
setlocal
set PYTHONUTF8=1
set PYTHON_MANAGER_AUTOMATIC_INSTALL=false
set "BENCH_CHECK=import struct, sys; sys.exit(sys.version_info < (3, 11) or struct.calcsize('P') < 8)"
py -3 -c "%BENCH_CHECK%" >nul 2>nul && goto launcher
python -c "%BENCH_CHECK%" >nul 2>nul && goto python
echo bench: this needs Python 3.11 or newer, 64-bit. Get it from https://www.python.org/downloads/windows/ then open a new window and run this command again. 1>&2
exit /b 2

:launcher
py -3 "%~dp0bench" %*
exit /b %errorlevel%

:python
python "%~dp0bench" %*
exit /b %errorlevel%
