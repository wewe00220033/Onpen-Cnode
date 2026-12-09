@echo off
setlocal
cd /d "%~dp0"

set "PYEXE=python.exe"
where python.exe >nul 2>&1 || set "PYEXE=C:\Python315\python.exe"

set "PYWEXE=pythonw.exe"
where pythonw.exe >nul 2>&1 || set "PYWEXE=C:\Python315\pythonw.exe"
for /f "usebackq delims=" %%w in (`powershell -NoProfile -Command "$p = (Get-Command '%PYEXE%' -ErrorAction SilentlyContinue).Source; if ($p) { Join-Path (Split-Path $p) 'pythonw.exe' } else { '%PYWEXE%' }"`) do if exist "%%w" set "PYWEXE=%%w"

set "BRIDGE_PORT=8024"
set "DRAIN_WAIT_SEC=385"
for /f "usebackq tokens=1,2 delims=|" %%p in (`powershell -NoProfile -Command "try { $c = Get-Content '%~dp0infinall_bridge_config.json' -Raw | ConvertFrom-Json; $pt = if ($c.server -and $c.server.port) { [int]$c.server.port } elseif ($c.port) { [int]$c.port } else { 8024 }; $dr = if ($c.timeouts -and $c.timeouts.graceful_drain_sec) { [int][Math]::Ceiling([double]$c.timeouts.graceful_drain_sec) } else { 180 }; $gs = if ($c.timeouts -and $c.timeouts.graceful_shutdown_sec) { [int][Math]::Ceiling([double]$c.timeouts.graceful_shutdown_sec) } else { 180 }; $bf = if ($c.timeouts -and $c.timeouts.drain_buffer_sec) { [int][Math]::Ceiling([double]$c.timeouts.drain_buffer_sec) } else { 25 }; $tot = $dr + $gs + $bf; Write-Output ($pt.ToString() + '|' + $tot.ToString()) } catch { '8024|385' }"`) do (
    set "BRIDGE_PORT=%%p"
    set "DRAIN_WAIT_SEC=%%q"
)

powershell -NoProfile -Command "$p = %BRIDGE_PORT%; $maxTicks = [Math]::Max(20, %DRAIN_WAIT_SEC% * 2); $force = ('%~1' -ieq '/force'); $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue; if ($c) { if (-not $force) { $shut = $false; try { $res = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $p + '/v1/admin/shutdown') -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 2; if ($res.ok) { $shut = $true } } catch {}; if ($shut) { for ($i = 0; $i -lt $maxTicks; $i++) { if (-not (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 } } }; if ($force -or (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)) { Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } } }" >nul 2>&1
if exist ".bridge.pid" del /f /q ".bridge.pid" >nul 2>&1

powershell -NoProfile -Command "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = '\"%PYWEXE%\" \"%~dp0infinall_opencode_bridge.py\" --replace'; CurrentDirectory = '%~dp0' }; if ($r.ReturnValue -ne 0) { exit 1 }" >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    wscript.exe "%~dp0run_infinall_silent.vbs"
)

powershell -NoProfile -Command "for ($i = 0; $i -lt 20; $i++) { try { $r = Invoke-RestMethod -Uri ('http://127.0.0.1:' + %BRIDGE_PORT% + '/health') -TimeoutSec 2; if ($r.status) { Write-Host ('[OK] Infinall Bridge alive on port ' + $r.port + ' (pool=' + $r.pool.active + ', effort=' + $r.defaults.effort + ')'); exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; Write-Host '[WARN] Bridge did not answer /health within 10s'; exit 1"
endlocal & exit /b %ERRORLEVEL%
