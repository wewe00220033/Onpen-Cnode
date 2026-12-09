<#
.SYNOPSIS
    Safe PC2 updater for Onpen-Cnode (supports -DryRun, blocks dirty tree, diverged branch, & tracked/staged/incoming sensitive files).
.NOTES
    - Never runs `git reset --hard` or destructive rollbacks automatically.
    - Note on -DryRun: `git fetch` updates remote refs inside `.git/` over the network,
      but NEVER modifies working tree files or local `.gitignore`d state (`accounts_infinall.json`, logs, etc.).
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoFetch,
    [string]$Remote = "origin",
    [string]$Branch = "main",
    [string]$RepoDir = "",
    [string]$ExpectedRepoRegex = '^(https://github\.com/|git@github\.com:)wewe00220033/Onpen-Cnode(\.git)?/?$',
    [string]$HealthUrl = "",
    [switch]$TestSimulateBridgeRestart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($RepoDir)) {
    $RepoDir = $PSScriptRoot
}
$RepoDir = (Resolve-Path $RepoDir).Path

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
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & git @args 2>$null
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Test-SensitivePath {
    param([string]$RelPath)
    if ([string]::IsNullOrWhiteSpace($RelPath)) { return $false }
    $norm = $RelPath.Trim().Replace('\', '/')
    foreach ($pat in $SensitivePatterns) {
        if ($norm -imatch $pat) { return $true }
    }
    return $false
}

function Get-BridgePort {
    param([string]$RootDir)
    $cfgPath = Join-Path $RootDir "infinall_bridge_config.json"
    if (Test-Path $cfgPath) {
        try {
            $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
            if ($cfg.server -and $cfg.server.port) { return [int]$cfg.server.port }
            if ($cfg.port) { return [int]$cfg.port }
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
    for ($i = 0; $i -lt $MaxAttempts; $i++) {
        try {
            $h = Invoke-RestMethod -Uri $Url -TimeoutSec 2
            $st = [string]$h.status
            $newPid = [string]$h.boot_pid
            if ($st -in @("ok", "degraded")) {
                if ($OldBootPid -and $newPid -eq $OldBootPid) {
                    Start-Sleep -Milliseconds 500
                    continue
                }
                Write-Host "[OK] Bridge alive on $Url (status=$st, boot_pid=$newPid, pool=$($h.pool.ready)/$($h.pool.total))."
                return $true
            }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "[WARN] Bridge did not confirm new process /health (ok|degraded) at $Url."
    return $false
}

Push-Location $RepoDir
try {
    if ($TestSimulateBridgeRestart -and -not [string]::IsNullOrWhiteSpace($HealthUrl)) {
        $ok = Verify-BridgeHealth -Url $HealthUrl -OldBootPid "old_pid_1" -MaxAttempts 2
        if ($ok) { exit 0 } else { exit 1 }
    }

    if (-not (Test-Path (Join-Path $RepoDir ".git"))) {
        Write-Output "[ERROR] Not a git repository: $RepoDir"
        exit 1
    }

    # 1. Verify remote URL identity with anchored regex before any fetch or merge
    $remoteUrl = (Invoke-Git remote get-url $Remote) | Out-String
    $remoteUrl = $remoteUrl.Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($remoteUrl)) {
        Write-Output "[BLOCKED] Remote '$Remote' is not configured."
        exit 1
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedRepoRegex) -and ($remoteUrl -notmatch $ExpectedRepoRegex)) {
        Write-Output "[BLOCKED] Remote '$Remote' URL ($remoteUrl) does not match expected anchored pattern '$ExpectedRepoRegex'."
        exit 1
    }

    # 2. Check working tree status FIRST (git status --porcelain)
    $rawDirty = @(Invoke-Git status --porcelain)
    if ($LASTEXITCODE -ne 0) { Write-Output "[ERROR] git status failed."; exit 1 }
    $dirty = @($rawDirty | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })

    # 3. Check committed tracked files (git ls-tree) and staged files (git diff --cached) separately
    $rawTree = @(Invoke-Git ls-tree -r HEAD --name-only)
    if ($LASTEXITCODE -ne 0) { Write-Output "[ERROR] git ls-tree failed."; exit 1 }
    $trackedSensitive = @($rawTree | Where-Object { Test-SensitivePath $_ })
    if ($trackedSensitive.Count -gt 0) {
        Write-Output "[BLOCKED] Sensitive file(s) are committed in HEAD (git ls-tree):"
        $trackedSensitive | ForEach-Object { Write-Output "  - $_" }
        Write-Output "Manual action required: remove from git history/index before syncing (never auto-reset)."
        exit 1
    }

    $rawStaged = @(Invoke-Git diff --cached --name-only)
    if ($LASTEXITCODE -ne 0) { Write-Output "[ERROR] git diff --cached failed."; exit 1 }
    $stagedSensitive = @($rawStaged | Where-Object { Test-SensitivePath $_ })
    if ($stagedSensitive.Count -gt 0) {
        Write-Output "[BLOCKED] Sensitive file(s) are staged in index (git diff --cached):"
        $stagedSensitive | ForEach-Object { Write-Output "  - $_" }
        Write-Output "Manual action required: git reset HEAD <file> (never auto-reset)."
        exit 1
    }

    # 4. Fetch remote refs (note: updates .git remote refs only; never touches working files)
    if (-not $NoFetch) {
        if ($DryRun) {
            Write-Output "[DRY-RUN] Note: 'git fetch $Remote $Branch' updates remote refs inside .git/ only; working files and local credentials are untouched."
        }
        $null = Invoke-Git fetch $Remote $Branch --quiet
        if ($LASTEXITCODE -ne 0) {
            Write-Output "[ERROR] git fetch $Remote $Branch failed."
            exit 1
        }
    }

    $targetRef = "$Remote/$Branch"
    $null = Invoke-Git rev-parse --verify $targetRef
    if ($LASTEXITCODE -ne 0) {
        Write-Output "[ERROR] Target ref '$targetRef' not found."
        exit 1
    }

    # 5. Fast-forward ancestry check BEFORE diff inspection
    $null = Invoke-Git merge-base --is-ancestor HEAD $targetRef
    if ($LASTEXITCODE -ne 0) {
        Write-Output "[BLOCKED] Local branch HEAD is NOT an ancestor of $targetRef (diverged or ahead). Refusing sync (no auto reset --hard)."
        Write-Output "Manual hint: inspect 'git log --oneline --graph --left-right HEAD...$targetRef'."
        exit 1
    }

    # 6. Inspect diff --name-status HEAD..origin/main (covers A, M, D, R*)
    $rawDiff = @(Invoke-Git diff --name-status "HEAD..$targetRef")
    if ($LASTEXITCODE -ne 0) {
        Write-Output "[ERROR] git diff --name-status failed."
        exit 1
    }
    $diffLines = @($rawDiff | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })

    $incomingSensitive = New-Object System.Collections.Generic.List[string]
    $changedPaths = New-Object System.Collections.Generic.List[string]
    foreach ($ln in $diffLines) {
        $parts = $ln -split "`t"
        $status = $parts[0].Trim()
        if ($parts.Count -ge 3 -and $status.StartsWith("R")) {
            $oldPath = $parts[1].Trim()
            $newPath = $parts[2].Trim()
            $changedPaths.Add($oldPath)
            $changedPaths.Add($newPath)
            if ((Test-SensitivePath $oldPath) -or (Test-SensitivePath $newPath)) {
                $incomingSensitive.Add("$status : $oldPath -> $newPath")
            }
        } elseif ($parts.Count -ge 2) {
            $p = $parts[1].Trim()
            $changedPaths.Add($p)
            if (Test-SensitivePath $p) {
                $incomingSensitive.Add("$status : $p")
            }
        }
    }

    if ($incomingSensitive.Count -gt 0) {
        Write-Output "[BLOCKED] Incoming diff touches sensitive path(s):"
        $incomingSensitive | ForEach-Object { Write-Output "  - $_" }
        exit 1
    }

    if ($DryRun) {
        Write-Output "[DRY-RUN] Working tree clean: $($dirty.Count -eq 0)"
        if ($dirty.Count -gt 0) {
            Write-Output "[DRY-RUN] Would REFUSE actual sync because local changes exist:"
            $dirty | ForEach-Object { Write-Output "  $_" }
        }
        if ($diffLines.Count -eq 0) {
            Write-Output "[DRY-RUN] Already up to date with $targetRef (0 changes)."
        } else {
            Write-Output "[DRY-RUN] Pending fast-forward changes from ${targetRef}:"
            $diffLines | ForEach-Object { Write-Output "  $_" }
        }
        exit 0
    }

    if ($dirty.Count -gt 0) {
        Write-Output "[BLOCKED] Working tree has uncommitted local changes. Refusing sync (no auto git reset --hard)."
        $dirty | ForEach-Object { Write-Output "  $_" }
        Write-Output "Inspect with 'git status' or stash/commit manually before syncing."
        exit 1
    }

    if ($diffLines.Count -eq 0) {
        Write-Output "[OK] Already up to date with $targetRef."
        exit 0
    }

    # 7. Fast-forward merge only
    $null = Invoke-Git merge --ff-only $targetRef
    if ($LASTEXITCODE -ne 0) {
        Write-Output "[BLOCKED] Fast-forward merge not possible. Resolve manually (no automatic reset --hard)."
        Write-Output "Manual hint: check 'git log --oneline --graph -n 10' before deciding."
        exit 1
    }

    Write-Output "[OK] Updated $($diffLines.Count) file entry(s) from $targetRef."

    $needsRestart = $false
    foreach ($cp in $changedPaths) {
        $n = $cp.Replace('\', '/')
        if ($n -match '^(infinall_opencode_bridge\.py|infinall_bridge_config\.json|infinall_runtime/|plugin/)') {
            $needsRestart = $true
            break
        }
    }

    if ($needsRestart) {
        $startBat = Join-Path $RepoDir "start_infinall_bridge.bat"
        if (-not (Test-Path $startBat)) {
            Write-Output "[WARN] start_infinall_bridge.bat not found; skipping restart."
            exit 0
        }
        $port = Get-BridgePort -RootDir $RepoDir
        $effHealthUrl = if ([string]::IsNullOrWhiteSpace($HealthUrl)) { "http://127.0.0.1:$port/health" } else { $HealthUrl }
        $oldPid = ""
        try {
            $pre = Invoke-RestMethod -Uri $effHealthUrl -TimeoutSec 2
            $oldPid = [string]$pre.boot_pid
        } catch { }

        Write-Output "[SYNC] Bridge/plugin files changed — running graceful restart via start_infinall_bridge.bat (port $port)..."
        & cmd /c "`"$startBat`""
        if ($LASTEXITCODE -ne 0) {
            Write-Output "[WARN] start_infinall_bridge.bat exited with code $LASTEXITCODE."
        }
        $null = Verify-BridgeHealth -Url $effHealthUrl -OldBootPid $oldPid -MaxAttempts 20
    } else {
        Write-Output "[SYNC] No bridge restart needed."
    }
    exit 0
}
finally {
    Pop-Location
}
