@echo off
setlocal
cd /d "%~dp0"

set "BRIDGE_PORT=8024"
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "try { $c = Get-Content '%~dp0infinall_bridge_config.json' -Raw | ConvertFrom-Json; if ($c.server -and $c.server.port) { [int]$c.server.port } elseif ($c.port) { [int]$c.port } else { 8024 } } catch { 8024 }"`) do set "BRIDGE_PORT=%%p"

powershell -NoProfile -Command "$p = %BRIDGE_PORT%; $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue; if ($c) { $shut = $false; try { $res = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $p + '/v1/admin/shutdown') -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 2; if ($res.ok) { $shut = $true } } catch {}; if ($shut) { for ($i = 0; $i -lt 36; $i++) { if (-not (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 } }; Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }" >nul 2>&1
if exist ".bridge.pid" del /f /q ".bridge.pid" >nul 2>&1
echo [STOPPED] Port %BRIDGE_PORT% cleared gracefully.
endlocal
