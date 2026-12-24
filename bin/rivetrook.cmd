@echo off
rem RivetRook launcher (Windows). Add this folder to PATH to run "rivetrook" anywhere.
setlocal
set "SCRIPT=%~dp0..\src\RivetRook.py"

rem Search PATH only ($PATH:): cmd would otherwise run a python.exe from the current folder.
rem Probe by running the interpreter: the Microsoft Store alias is on PATH but cannot run scripts.
set "PY="
set "WHERE=%SystemRoot%\System32\where.exe"
for %%N in (python.exe python.bat) do for /f "delims=" %%P in ('%WHERE% $PATH:%%N 2^>nul ^<nul') do if not defined PY (
    call "%%P" -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1 <nul && set "PY=%%P"
)
if defined PY goto :python
for /f "delims=" %%P in ('%WHERE% $PATH:py.exe 2^>nul ^<nul') do if not defined PY (
    "%%P" -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1 <nul && set "PY=%%P"
)
if defined PY goto :py
echo RivetRook: Python 3.8+ not found. Install it with: winget install -e --id Python.Python.3.14
exit /b 1

:python
"%PY%" "%SCRIPT%" %*
exit /b %ERRORLEVEL%

:py
"%PY%" -3 "%SCRIPT%" %*
exit /b %ERRORLEVEL%
