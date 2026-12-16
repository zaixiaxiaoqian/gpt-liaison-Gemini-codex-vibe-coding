@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1

set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
set "INSTALLER=%REPO_DIR%\scripts\install.py"

if not exist "%INSTALLER%" (
    echo [ERROR] Cannot find "%INSTALLER%". Please keep install.bat inside the gpt-bridge folder.
    goto :maybe_pause_fail
)

set "PY_CMD="
where python >nul 2>&1
if not errorlevel 1 (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY_CMD=py -3"
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10+ was not found on PATH ^(neither `python` nor `py -3`^).
    echo Please install Python 3.10+ from https://www.python.org/downloads/ and check "Add python.exe to PATH".
    goto :maybe_pause_fail
)

%PY_CMD% "%INSTALLER%" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" goto :maybe_pause_fail

call :should_pause %*
if "%DO_PAUSE%"=="1" pause
exit /b 0

:maybe_pause_fail
call :should_pause %*
if "%DO_PAUSE%"=="1" pause
exit /b 1

:should_pause
set "DO_PAUSE=0"
echo(%* | findstr /i "\-\-no-pause" >nul 2>&1
if not errorlevel 1 exit /b 0
echo(%cmdcmdline% | findstr /i "%~nx0" >nul 2>&1
if not errorlevel 1 set "DO_PAUSE=1"
exit /b 0
