<#
.SYNOPSIS
    Safe PC2 updater for Onpen-Cnode with one-shot, dry-run, and polling watch modes.
.NOTES
    Never uses reset --hard. All nine safety gates run on every synchronization attempt.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoFetch,
    [switch]$Watch,
    [switch]$StopWatch,
    [int]$IntervalSec = 60,
    [string]$Remote = "origin",
    [string]$Branch = "main",
    [string]$RepoDir = "",
    [string]$ExpectedRepoRegex = '^(https://github\.com/|git@github\.com:)wewe00220033/Onpen-Cnode(\.git)?/?$',
    [string]$HealthUrl = "",
    [switch]$TestSimulateBridgeRestart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($RepoDir)) { $RepoDir = $PSScriptRoot }
$RepoDir = (Resolve-Path $RepoDir).Path
$LockPath = Join-Path $RepoDir ".sync_watch.lock"
$script:GitExitCode = 0

$SensitivePatterns = @(
    '(^|[\\/])accounts_infinall\.json$',
    '(^|[\\/])cooldowns_infinall\.json$',
    '(^|[\\/])models_cache_infinall\.json$',
    '(^|[\\/])infinall_sessions\.json$',
    '(^|[\\/])infinall_telemetry_totals\.json$',
    '(^|[\\/])chat_history\.json$',
    '(^|[\\/])session_plans([\\/]|$)',
    '\.quarantine\.json$',
    '\.log$',
    '\.jsonl$',
    '\.har$',
    '(^|[\\/])har([\\/]|$)',
    '(^|[\\/])\.bridge\.pid',
    '(^|[\\/])\.env(\.|$)',
    '(^|[\\/]).*(secret|cookie|private_key).*\.(json|txt|pem|key)$',
    '\.(pem|key)$'
)

function Invoke-Git {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$GitArgs)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & git -C $RepoDir @GitArgs 2>&1
        $script:GitExitCode = $LASTEXITCODE
        return $output
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Test-SensitivePath {
    param([string]$RelPath)
    if ([string]::IsNullOrWhiteSpace($RelPath)) { return $false }
    $normalized = $RelPath.Trim().Replace('\', '/')
    foreach ($pattern in $SensitivePatterns) {
        if ($normalized -imatch $pattern) { return $true }
    }
    return $false
}

function Get-BridgePort {
    param([string]$RootDir)
    $configPath = Join-Path $RootDir "infinall_bridge_config.json"
    if (Test-Path -LiteralPath $configPath) {
        try {
            $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
            if ($config.server -and $config.server.port) { return [int]$config.server.port }
            if ($config.port) { return [int]$config.port }
        } catch { }
    }
    return 8024
}

function Verify-BridgeHealth {
    param(
        [string]$Url,
        [string]$OldBootPid = "",
        [int]$MaxAttempts = 20
    )
    for ($attempt = 0; $attempt -lt $MaxAttempts; $attempt++) {
        try {
            $health = Invoke-RestMethod -Uri $Url -TimeoutSec 2
            $status = [string]$health.status
            $newPid = [string]$health.boot_pid
            if ($status -in @("ok", "degraded")) {
                if ($OldBootPid -and $newPid -eq $OldBootPid) {
                    Start-Sleep -Milliseconds 500
                    continue
                }
                Write-Host "[OK] Bridge alive on $Url (status=$status, boot_pid=$newPid, pool=$($health.pool.ready)/$($health.pool.total))."
                return $true
            }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "[WARN] Bridge did not confirm health (ok|degraded) at $Url after restart."
    return $false
}

function Invoke-SyncOnce {
    if (-not (Test-Path -LiteralPath (Join-Path $RepoDir ".git") -PathType Container)) {
        Write-Host "[ERROR] Not a git repository: $RepoDir"
        return 1
    }

    # Gate 1: verify the configured remote identity.
    $remoteUrl = ((Invoke-Git remote get-url $Remote) | Out-String).Trim()
    if ($script:GitExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($remoteUrl)) {
        Write-Host "[BLOCKED] Remote '$Remote' is not configured."
        return 1
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedRepoRegex) -and $remoteUrl -notmatch $ExpectedRepoRegex) {
        Write-Host "[BLOCKED] Remote '$Remote' URL ($remoteUrl) does not match the expected repository."
        return 1
    }

    # Gate 2: inspect the working tree before fetch or merge.
    $dirty = @(Invoke-Git status --porcelain)
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git status failed."; return 1 }
    $dirty = @($dirty | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })

    # Gate 3: reject sensitive files already committed in HEAD.
    $tracked = @(Invoke-Git ls-tree -r HEAD --name-only)
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git ls-tree failed."; return 1 }
    $trackedSensitive = @($tracked | Where-Object { Test-SensitivePath ([string]$_) })
    if ($trackedSensitive.Count -gt 0) {
        Write-Host "[BLOCKED] Sensitive file(s) are committed in HEAD:"
        $trackedSensitive | ForEach-Object { Write-Output "  - $_" }
        return 1
    }

    # Gate 4: reject sensitive files staged in the local index.
    $staged = @(Invoke-Git diff --cached --name-only)
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git diff --cached failed."; return 1 }
    $stagedSensitive = @($staged | Where-Object { Test-SensitivePath ([string]$_) })
    if ($stagedSensitive.Count -gt 0) {
        Write-Host "[BLOCKED] Sensitive file(s) are staged in the local index:"
        $stagedSensitive | ForEach-Object { Write-Output "  - $_" }
        return 1
    }

    # Gate 5: fetch and verify the target remote ref.
    if (-not $NoFetch) {
        if ($DryRun) { Write-Output "[DRY-RUN] Fetch updates remote refs only; it does not modify working files." }
        $fetchOutput = @(Invoke-Git fetch $Remote $Branch --quiet)
        if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git fetch failed: $($fetchOutput -join ' ')"; return 1 }
    }
    $targetRef = "$Remote/$Branch"
    $null = Invoke-Git rev-parse --verify $targetRef
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] Target ref '$targetRef' not found."; return 1 }

    # Gate 6: require a fast-forward ancestry relationship.
    $null = Invoke-Git merge-base --is-ancestor HEAD $targetRef
    if ($script:GitExitCode -ne 0) {
        Write-Host "[BLOCKED] Local HEAD is not an ancestor of $targetRef (ahead or diverged)."
        return 1
    }

    # Gate 7: inspect every incoming add/modify/delete/rename path.
    $diffLines = @(Invoke-Git diff --name-status "HEAD..$targetRef")
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] Incoming diff inspection failed."; return 1 }
    $diffLines = @($diffLines | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })
    $incomingSensitive = New-Object System.Collections.Generic.List[string]
    $changedPaths = New-Object System.Collections.Generic.List[string]
    foreach ($line in $diffLines) {
        $parts = ([string]$line) -split "`t"
        $status = $parts[0].Trim()
        if ($parts.Count -ge 3 -and $status.StartsWith("R")) {
            $oldPath = $parts[1].Trim()
            $newPath = $parts[2].Trim()
            $changedPaths.Add($oldPath)
            $changedPaths.Add($newPath)
            if ((Test-SensitivePath $oldPath) -or (Test-SensitivePath $newPath)) { $incomingSensitive.Add("$status : $oldPath -> $newPath") }
        } elseif ($parts.Count -ge 2) {
            $path = $parts[1].Trim()
            $changedPaths.Add($path)
            if (Test-SensitivePath $path) { $incomingSensitive.Add("$status : $path") }
        }
    }
    if ($incomingSensitive.Count -gt 0) {
        Write-Host "[BLOCKED] Incoming diff touches sensitive path(s):"
        $incomingSensitive | ForEach-Object { Write-Output "  - $_" }
        return 1
    }

    # Gate 8: dry-run report or reject a dirty working tree before merge.
    if ($DryRun) {
        Write-Host "[DRY-RUN] Working tree clean: $($dirty.Count -eq 0)"
        if ($dirty.Count -gt 0) {
            Write-Host "[DRY-RUN] Actual sync would refuse these local changes:"
            $dirty | ForEach-Object { Write-Output "  $_" }
        }
        if ($diffLines.Count -eq 0) { Write-Output "[DRY-RUN] Already up to date with $targetRef." }
        else {
            Write-Host "[DRY-RUN] Pending fast-forward changes from ${targetRef}:"
            $diffLines | ForEach-Object { Write-Output "  $_" }
        }
        return 0
    }
    if ($dirty.Count -gt 0) {
        Write-Host "[BLOCKED] Working tree has uncommitted local changes; no files were reset."
        $dirty | ForEach-Object { Write-Output "  $_" }
        return 1
    }
    if ($diffLines.Count -eq 0) { Write-Output "[OK] Already up to date with $targetRef."; return 0 }

    # Gate 9: perform a fast-forward-only merge.
    $mergeOutput = @(Invoke-Git merge --ff-only $targetRef)
    if ($script:GitExitCode -ne 0) { Write-Output "[BLOCKED] Fast-forward merge failed: $($mergeOutput -join ' ')"; return 1 }
    Write-Host "[OK] Updated $($diffLines.Count) file entry(s) from $targetRef."

    $needsRestart = $false
    foreach ($changedPath in $changedPaths) {
        $normalized = $changedPath.Replace('\', '/')
        if ($normalized -match '^(infinall_opencode_bridge\.py|infinall_bridge_config\.json|infinall_runtime/|plugin/)') {
            $needsRestart = $true
            break
        }
    }

    if ($needsRestart) {
        $startBat = Join-Path $RepoDir "start_infinall_bridge.bat"
        if (-not (Test-Path -LiteralPath $startBat -PathType Leaf)) {
            Write-Host "[WARN] start_infinall_bridge.bat not found; skipping restart."
            return 0
        }
        $port = Get-BridgePort -RootDir $RepoDir
        $effectiveHealthUrl = if ([string]::IsNullOrWhiteSpace($HealthUrl)) { "http://127.0.0.1:$port/health" } else { $HealthUrl }
        Write-Host "[SYNC] Bridge/runtime/config files changed; restarting bridge on port $port."
        & cmd /c "`"$startBat`""
        if ($LASTEXITCODE -ne 0) { Write-Output "[WARN] start_infinall_bridge.bat exited with code $LASTEXITCODE." }
        $null = Verify-BridgeHealth -Url $effectiveHealthUrl -MaxAttempts 20
    } else {
        Write-Host "[SYNC] No bridge restart needed."
    }
    return 0
}

function Get-LockPid {
    if (-not (Test-Path -LiteralPath $LockPath -PathType Leaf)) { return 0 }
    $raw = (Get-Content -LiteralPath $LockPath -Raw).Trim()
    $pidValue = 0
    if ([int]::TryParse($raw, [ref]$pidValue)) { return $pidValue }
    return 0
}

function Test-ProcessAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return $null -ne (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Stop-SyncWatcher {
    $lockPid = Get-LockPid
    if ($lockPid -gt 0 -and $lockPid -ne $PID -and (Test-ProcessAlive $lockPid)) {
        Stop-Process -Id $lockPid -Force -ErrorAction Stop
        Write-Host "[OK] Stopped sync watcher PID $lockPid."
    } elseif ($lockPid -eq $PID) {
        Write-Host "[WARN] Lock points to the current process; not stopping itself."
    } else {
        Write-Host "[OK] No active sync watcher found."
    }
    Remove-Item -LiteralPath $LockPath -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] Sync watcher lock removed."
    return 0
}

function Start-SyncWatcher {
    $existingPid = Get-LockPid
    if ($existingPid -gt 0 -and (Test-ProcessAlive $existingPid)) {
        Write-Host "[BLOCKED] Sync watcher already running as PID $existingPid."
        return 1
    }
    if ($IntervalSec -lt 5) { Write-Output "[BLOCKED] IntervalSec must be at least 5."; return 1 }
    try {
        Set-Content -LiteralPath $LockPath -Value $PID -Encoding ASCII
        Write-Host "[WATCH] PC2 sync watcher started (PID $PID, interval ${IntervalSec}s)."
        while ($true) {
            $result = Invoke-SyncOnce
            if ($result -ne 0) { Write-Output "[WATCH] Sync attempt blocked/failed; retrying in ${IntervalSec}s." }
            Start-Sleep -Seconds $IntervalSec
        }
    } finally {
        Remove-Item -LiteralPath $LockPath -Force -ErrorAction SilentlyContinue
        Write-Host "[WATCH] PC2 sync watcher stopped; lock removed."
    }
}

if ($TestSimulateBridgeRestart -and -not [string]::IsNullOrWhiteSpace($HealthUrl)) {
    $healthy = Verify-BridgeHealth -Url $HealthUrl -OldBootPid "old_pid_1" -MaxAttempts 2
    if ($healthy) { exit 0 }
    exit 1
}
if ($StopWatch) { exit (Stop-SyncWatcher) }
if ($Watch) { exit (Start-SyncWatcher) }
exit (Invoke-SyncOnce)
