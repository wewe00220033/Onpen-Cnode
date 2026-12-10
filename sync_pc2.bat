@echo off
setlocal EnableExtensions
set "ARGS="
set "WATCH_MODE=0"

:parse
if "%~1"=="" goto run
if /I "%~1"=="--watch" set "ARGS=%ARGS% -Watch" & set "WATCH_MODE=1" & shift & goto parse
if /I "%~1"=="-Watch" set "ARGS=%ARGS% -Watch" & set "WATCH_MODE=1" & shift & goto parse
if /I "%~1"=="--stop" set "ARGS=%ARGS% -StopWatch" & shift & goto parse
if /I "%~1"=="--stop-watch" set "ARGS=%ARGS% -StopWatch" & shift & goto parse
if /I "%~1"=="-StopWatch" set "ARGS=%ARGS% -StopWatch" & shift & goto parse
if /I "%~1"=="--dry-run" set "ARGS=%ARGS% -DryRun" & shift & goto parse
if /I "%~1"=="-DryRun" set "ARGS=%ARGS% -DryRun" & shift & goto parse
if /I "%~1"=="--no-fetch" set "ARGS=%ARGS% -NoFetch" & shift & goto parse
if /I "%~1"=="-NoFetch" set "ARGS=%ARGS% -NoFetch" & shift & goto parse
if /I "%~1"=="--interval" goto interval
if /I "%~1"=="--interval-sec" goto interval
if /I "%~1"=="-IntervalSec" goto interval
echo [ERROR] Unknown argument: %~1
exit /b 2

:interval
if "%~2"=="" echo [ERROR] Missing value after %~1 & exit /b 2
set "ARGS=%ARGS% -IntervalSec %~2"
shift
shift
goto parse

:run
if "%WATCH_MODE%"=="1" (
    start "Onpen-Cnode PC2 Sync Watcher" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_pc2.ps1" -RepoDir "%~dp0." %ARGS%
    exit /b 0
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_pc2.ps1" -RepoDir "%~dp0." %ARGS%
exit /b %ERRORLEVEL%
