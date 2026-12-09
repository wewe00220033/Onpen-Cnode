@echo off
setlocal
set "DRY_FLAG="
set "NOFETCH_FLAG="
:parse
if "%~1"=="" goto run
if /I "%~1"=="--dry-run" set "DRY_FLAG=-DryRun"
if /I "%~1"=="-DryRun" set "DRY_FLAG=-DryRun"
if /I "%~1"=="--no-fetch" set "NOFETCH_FLAG=-NoFetch"
if /I "%~1"=="-NoFetch" set "NOFETCH_FLAG=-NoFetch"
shift
goto parse

:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_pc2.ps1" -RepoDir "%~dp0." %DRY_FLAG% %NOFETCH_FLAG%
exit /b %ERRORLEVEL%
