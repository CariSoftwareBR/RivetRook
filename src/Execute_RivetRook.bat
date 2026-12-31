@echo off
setlocal enabledelayedexpansion

REM cmd looks in the current folder first: never run a python/pwsh/git dropped there.
if not defined NoDefaultCurrentDirectoryInExePath set "NoDefaultCurrentDirectoryInExePath=1"
cd /d "%~dp0"

call :find_python
if defined PY_EXE goto :run

echo.
echo  [!] Python nao foi encontrado no sistema.
echo      Python e um pre-requisito para executar o RivetRook.
echo.
set /p "INSTALL=  Deseja instalar o Python 3.14 agora via winget? (S/N): "
if /i "!INSTALL!"=="S" goto :install
if /i "!INSTALL!"=="Y" goto :install

echo.
echo  [X] Instalacao cancelada. Encerrando.
echo.
pause
exit /b 1

:install
call :find_on_path winget WINGET_EXE
if not defined WINGET_EXE (
    echo.
    echo  [X] winget nao esta disponivel neste sistema.
    echo      Instale o "App Installer" pela Microsoft Store e tente novamente,
    echo      ou instale o Python manualmente em https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

echo.
echo  [*] Instalando Python 3.14 via winget...
echo.
"%WINGET_EXE%" install -e --id Python.Python.3.14
if %ERRORLEVEL% neq 0 (
    echo.
    echo  [X] Falha ao instalar o Python via winget.
    echo.
    pause
    exit /b 1
)

echo.
echo  [OK] Python instalado com sucesso.
echo       Feche este terminal e abra novamente para que o PATH seja atualizado,
echo       em seguida execute este arquivo (Execute_RivetRook.bat) novamente.
echo.
pause
exit /b 0

:run
if not exist "%~dp0RivetRook.py" (
    echo.
    echo  [X] Arquivo nao encontrado: "%~dp0RivetRook.py"
    echo.
    pause
    exit /b 1
)

REM If Git is installed but not on PATH, add it for this session only.
call :find_on_path git GIT_EXE
if not defined GIT_EXE (
    if exist "C:\Program Files\Git\bin\git.exe" (
        set "PATH=C:\Program Files\Git\bin;!PATH!"
    ) else if exist "C:\Program Files (x86)\Git\bin\git.exe" (
        set "PATH=C:\Program Files (x86)\Git\bin;!PATH!"
    )
)

set "PS_EXE="
call :find_on_path pwsh PS_EXE
if defined PS_EXE goto :launch

echo.
echo  [!] PowerShell 7+ (pwsh) nao foi encontrado.
echo      O RivetRook requer o PowerShell 7+ para funcionar corretamente.
echo.
set /p "INSTALL_PS=  Deseja instalar o PowerShell 7.6.0 agora? (S/N): "
if /i "!INSTALL_PS!"=="S" goto :install_pwsh
if /i "!INSTALL_PS!"=="Y" goto :install_pwsh
goto :pwsh_fail

:install_pwsh
echo.
echo  [*] Baixando PowerShell 7.6.0...
set "RR_TMP=%TEMP%\rivetrook-pwsh-%RANDOM%%RANDOM%"
mkdir "%RR_TMP%" >nul 2>&1
if not exist "%RR_TMP%" goto :pwsh_fail
set "RR_MSI=%RR_TMP%\PowerShell-7.6.0-win-x64.msi"
curl -fsSL -o "%RR_MSI%" "https://github.com/PowerShell/PowerShell/releases/download/v7.6.0/PowerShell-7.6.0-win-x64.msi"
if %ERRORLEVEL% neq 0 (
    echo.
    echo  [X] Falha ao baixar o PowerShell 7.6.0.
    rd /s /q "%RR_TMP%" >nul 2>&1
    goto :pwsh_fail
)

echo  [*] Instalando PowerShell 7.6.0 (pode pedir permissao de administrador)...
msiexec /i "%RR_MSI%" /quiet ADD_EXPLORER_CONTEXT_MENU_OPENPOWERSHELL=1 ADD_FILE_CONTEXT_MENU_RUNPOWERSHELL=1 ENABLE_PSREMOTING=0 REGISTER_MANIFEST=1 USE_MU=1 ENABLE_MU=1 ADD_PATH=1
set "MSI_RC=%ERRORLEVEL%"
rd /s /q "%RR_TMP%" >nul 2>&1
if not "%MSI_RC%"=="0" (
    echo.
    echo  [X] Falha ao instalar o PowerShell 7.6.0.
    goto :pwsh_fail
)

REM Refresh PATH in this process so pwsh is found without a new terminal.
for /f "tokens=2*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "SYS_PATH=%%B"
for /f "tokens=2*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USR_PATH=%%B"
REM "call" expands %SystemRoot% etc., which the registry stores unexpanded
call set "PATH=%SYS_PATH%;%USR_PATH%"

call :find_on_path pwsh PS_EXE
if defined PS_EXE (
    echo.
    echo  [OK] PowerShell 7.6.0 instalado com sucesso.
    echo.
    goto :launch
)

:pwsh_fail
echo.
echo  [X] Nao foi possivel instalar o PowerShell 7+ automaticamente.
echo      Baixe e instale manualmente:
echo.
echo      https://github.com/PowerShell/PowerShell/releases/download/v7.6.0/PowerShell-7.6.0-win-x64.msi
echo.
echo      Apos instalar, feche e reabra o terminal, e execute este arquivo novamente.
echo.
pause
exit /b 1

:launch
if not defined PS_EXE (
    call :find_on_path powershell PS_EXE
)
if not defined PS_EXE set "PS_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
REM Path via environment variable: an apostrophe in the folder would break the command
set "RIVETROOK_SCRIPT=%~dp0RivetRook.py"
set "RIVETROOK_PY=%PY_EXE%"
if defined PY_EXE_ARGS (
    start "RivetRook" "%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -NoExit -Command "& $env:RIVETROOK_PY -3 $env:RIVETROOK_SCRIPT"
) else (
    start "RivetRook" "%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -NoExit -Command "& $env:RIVETROOK_PY $env:RIVETROOK_SCRIPT"
)
exit /b 0

:find_python
set "PY_EXE="
call :find_on_path python CANDIDATE
if defined CANDIDATE (
    "%CANDIDATE%" -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1
    if not errorlevel 1 (
        set "PY_EXE=%CANDIDATE%"
        goto :eof
    )
)
call :find_on_path py CANDIDATE
if defined CANDIDATE (
    "%CANDIDATE%" -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1
    if not errorlevel 1 (
        set "PY_EXE=%CANDIDATE%"
        set "PY_EXE_ARGS=-3"
    )
)
goto :eof

:find_on_path
REM %1 = command name, %2 = variable to set with the first PATH hit outside cwd.
set "%~2="
for /f "delims=" %%I in ('where.exe %~1 2^>nul') do (
    set "HIT=%%~fI"
    set "HITDIR=%%~dpI"
    if /i not "!HITDIR!"=="%~dp0" if /i not "!HITDIR!"=="%CD%\" (
        set "%~2=%%~fI"
        goto :eof
    )
)
goto :eof
