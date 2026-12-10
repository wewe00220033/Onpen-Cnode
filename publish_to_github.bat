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
if /I "%~1"=="--auto" set "ARGS=%ARGS% -Auto" & shift & goto parse
if /I "%~1"=="-Auto" set "ARGS=%ARGS% -Auto" & shift & goto parse
if /I "%~1"=="--dry-run" set "ARGS=%ARGS% -DryRun" & shift & goto parse
if /I "%~1"=="-DryRun" set "ARGS=%ARGS% -DryRun" & shift & goto parse
if /I "%~1"=="--force-secrets" set "ARGS=%ARGS% -ForceSecrets" & shift & goto parse
if /I "%~1"=="-ForceSecrets" set "ARGS=%ARGS% -ForceSecrets" & shift & goto parse
if /I "%~1"=="--debounce" goto debounce
if /I "%~1"=="--debounce-sec" goto debounce
if /I "%~1"=="-DebounceSec" goto debounce
echo [ERROR] Unknown argument: %~1
exit /b 2

:debounce
if "%~2"=="" echo [ERROR] Missing value after %~1 & exit /b 2
set "ARGS=%ARGS% -DebounceSec %~2"
shift
shift
goto parse

:run
if "%WATCH_MODE%"=="1" (
    start "Onpen-Cnode Publish Watcher" /min powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publish_to_github.ps1" -RepoDir "%~dp0." %ARGS%
    exit /b 0
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publish_to_github.ps1" -RepoDir "%~dp0." %ARGS%
exit /b %ERRORLEVEL%
