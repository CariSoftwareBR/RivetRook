@echo off
rem Look for python on PATH only, never in the current folder.
setlocal
set "SCRIPT=%~dp0..\src\RivetRook.py"

if not defined NoDefaultCurrentDirectoryInExePath set "NoDefaultCurrentDirectoryInExePath=1" & set "RIVETROOK_CWD_GUARD=1"
python -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1 && goto :python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1 && goto :py
echo RivetRook: Python 3.8+ not found. Install it with: winget install -e --id Python.Python.3.14
exit /b 1

:python
python "%SCRIPT%" %*
exit /b

:py
py -3 "%SCRIPT%" %*
exit /b
