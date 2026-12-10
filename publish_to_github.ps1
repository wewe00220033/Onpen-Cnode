<#
.SYNOPSIS
    Safely mirrors publishable PC1 development files into Onpen-Cnode and optionally commits/pushes them.
.NOTES
    PowerShell 5.1 compatible. Dry-run never copies, stages, commits, or pushes files.
#>
[CmdletBinding()]
param(
    [string]$DevDir = "D:\SMS\.Open-Code-InfinAll.ai",
    [string]$RepoDir = "D:\SMS\Onpen-Cnode",
    [switch]$Auto,
    [switch]$Watch,
    [switch]$StopWatch,
    [int]$DebounceSec = 15,
    [switch]$DryRun,
    [switch]$ForceSecrets,
    [string]$Remote = "origin",
    [string]$Branch = "main",
    [string]$ExpectedRepoRegex = '^(https://github\.com/|git@github\.com:)wewe00220033/Onpen-Cnode(\.git)?/?$',
    [switch]$TestSecretGate,
    [string]$TestPath = "",
    [string]$TestContent = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Exclude = @(
    '(^|/)\.git(/|$)',
    '^accounts_infinall\.json$',
    '^cooldowns.*',
    '^models_cache_infinall\.json$',
    '^infinall_sessions(\.json$|/)',
    '^infinall_telemetry_totals\.json$',
    '^chat_history\.json$',
    '^session_plans(/|$)',
    '\.quarantine\.json$',
    '\.log$',
    '\.jsonl$',
    '\.har$',
    '(^|/)har(/|$)',
    '(^|/)\.bridge\.pid',
    '\.lock$',
    '\.bak.*$',
    '\.tmp$',
    '(^|/)backups(/|$)',
    '(^|/)_tmp_',
    '(^|/)__pycache__(/|$)',
    '\.py[cod]$',
    '(^|/)\.pytest_cache(/|$)',
    '(^|/)\.useai(/|$)',
    '(^|/)\.venv(/|$)',
    '(^|/)venv(/|$)',
    '(^|/)node_modules(/|$)',
    '^\.env($|\.)',
    '(^|/)desktop\.ini$',
    '(^|/)Thumbs\.db$',
    '(^|/)\.DS_Store$',
    '^scratch(/|$)',
    '^tmp(/|$)',
    '^\.gitignore$',
    '^README\.md$',
    '^AI_SETUP_PROMPT\.md$',
    '^LICENSE$',
    '^accounts_infinall\.example\.json$',
    '^sync_pc2\.(bat|ps1)$',
    '^publish_to_github\.(bat|ps1)$'
)

$SensitivePatterns = @(
    '(^|/)accounts_infinall\.json$',
    '(^|/)cooldowns.*',
    '(^|/)models_cache_infinall\.json$',
    '(^|/)infinall_sessions(\.json$|/)',
    '(^|/)infinall_telemetry_totals\.json$',
    '(^|/)chat_history\.json$',
    '(^|/)session_plans(/|$)',
    '\.quarantine\.json$',
    '\.log$',
    '\.jsonl$',
    '\.har$',
    '(^|/)har(/|$)',
    '(^|/)\.bridge\.pid',
    '(^|/)\.env($|\.)',
    '(^|/).*(secret|cookie|private_key).*\.(json|txt|pem|key)$',
    '\.(pem|key)$'
)

$GeneralSecretRegex = '(?i)(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|Bearer\s+[A-Za-z0-9._-]{20,}|(access|refresh)_token"?\s*[:=]\s*"?[A-Za-z0-9._-]{16,}|-----BEGIN\s+(RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE KEY-----)'
$JwtRegex = '(?i)eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(\.[A-Za-z0-9_-]{1,})?'
$LockPath = Join-Path $RepoDir ".publish_watch.lock"
$script:GitExitCode = 0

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

function Normalize-RelativePath {
    param([string]$Path)
    return $Path.Trim().Replace('\', '/')
}

function Test-ExcludedPath {
    param([string]$RelPath)
    $normalized = Normalize-RelativePath $RelPath
    foreach ($pattern in $Exclude) {
        if ($normalized -imatch $pattern) { return $true }
    }
    return $false
}

function Test-SensitivePath {
    param([string]$RelPath)
    $normalized = Normalize-RelativePath $RelPath
    foreach ($pattern in $SensitivePatterns) {
        if ($normalized -imatch $pattern) { return $true }
    }
    return $false
}

function Test-SecretContent {
    param(
        [string]$RelPath,
        [string]$Content
    )
    $normalized = Normalize-RelativePath $RelPath
    $isTestFile = $normalized -imatch '(^|/)tests?/'
    if ($isTestFile) {
        $hardKeyRegex = '(?i)(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN\s+(RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE KEY-----)'
        return ($Content -match $hardKeyRegex)
    }
    if ($Content -match $GeneralSecretRegex) { return $true }
    if ($Content -match $JwtRegex) { return $true }
    return $false
}

function Reset-StagedIndex {
    $null = Invoke-Git reset --quiet
    if ($script:GitExitCode -ne 0) {
        Write-Host "[WARN] Could not reset the staged index automatically. Run 'git reset' manually."
    } else {
        Write-Host "[ROLLBACK] Staged index reset; working-tree files were left intact."
    }
}

function Test-StagedGate {
    if ($ForceSecrets) {
        Write-Host "[WARN] -ForceSecrets bypassed the staged secret gate."
        return $true
    }

    $stagedPaths = @(Invoke-Git -c core.quotepath=false diff --cached --name-only --diff-filter=ACMR)
    if ($script:GitExitCode -ne 0) { throw "git diff --cached --name-only failed." }
    $stagedPaths = @($stagedPaths | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })

    $blockedPaths = @($stagedPaths | Where-Object { Test-SensitivePath ([string]$_) })
    if ($blockedPaths.Count -gt 0) {
        Write-Host "[BLOCKED] Sensitive filename(s) are staged:"
        $blockedPaths | ForEach-Object { Write-Output "  - $_" }
        Reset-StagedIndex
        return $false
    }

    $blockedContent = New-Object System.Collections.Generic.List[string]
    foreach ($path in $stagedPaths) {
        $pathText = [string]$path
        $contentLines = @(Invoke-Git show ":$pathText")
        if ($script:GitExitCode -ne 0) { throw "Could not inspect staged content for '$pathText'." }
        $content = $contentLines -join "`n"
        if (Test-SecretContent -RelPath $pathText -Content $content) {
            $blockedContent.Add($pathText)
        }
    }

    if ($blockedContent.Count -gt 0) {
        Write-Host "[BLOCKED] Secret-like content detected in staged file(s):"
        $blockedContent | ForEach-Object { Write-Output "  - $_" }
        Reset-StagedIndex
        return $false
    }

    Write-Host "[OK] Staged filename/content secret gate passed ($($stagedPaths.Count) file(s))."
    return $true
}

function Assert-PublishPreconditions {
    if (-not (Test-Path -LiteralPath $DevDir -PathType Container)) { throw "Dev directory not found: $DevDir" }
    if (-not (Test-Path -LiteralPath (Join-Path $RepoDir ".git") -PathType Container)) { throw "Not a git repository: $RepoDir" }

    $currentBranch = ((Invoke-Git rev-parse --abbrev-ref HEAD) | Out-String).Trim()
    if ($script:GitExitCode -ne 0) { throw "Could not determine current branch." }
    if ($currentBranch -ne $Branch) { throw "[BLOCKED] Current branch '$currentBranch' is not required branch '$Branch'." }

    $remoteUrl = ((Invoke-Git remote get-url $Remote) | Out-String).Trim()
    if ($script:GitExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($remoteUrl)) { throw "[BLOCKED] Remote '$Remote' is not configured." }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedRepoRegex) -and $remoteUrl -notmatch $ExpectedRepoRegex) {
        throw "[BLOCKED] Remote URL '$remoteUrl' does not match the expected repository."
    }

    Write-Host "[CHECK] Fetching $Remote $Branch before mirroring..."
    $fetchOutput = @(Invoke-Git fetch $Remote $Branch --quiet)
    if ($script:GitExitCode -ne 0) { throw "git fetch $Remote $Branch failed: $($fetchOutput -join ' ')" }

    $targetRef = "$Remote/$Branch"
    $null = Invoke-Git rev-parse --verify $targetRef
    if ($script:GitExitCode -ne 0) { throw "Target ref '$targetRef' was not found." }

    $null = Invoke-Git merge-base --is-ancestor $targetRef HEAD
    $remoteIsAncestor = $script:GitExitCode -eq 0
    $null = Invoke-Git merge-base --is-ancestor HEAD $targetRef
    $headIsAncestor = $script:GitExitCode -eq 0
    if ($headIsAncestor -and -not $remoteIsAncestor) {
        throw "[BLOCKED] Local HEAD is behind $targetRef. Fast-forward locally before publishing."
    }
    if (-not $headIsAncestor -and -not $remoteIsAncestor) {
        throw "[BLOCKED] Local HEAD has diverged from $targetRef. Resolve manually before publishing."
    }
    Write-Host "[OK] Branch/remote ancestry pre-check passed ($currentBranch -> $targetRef)."
}

function Get-MirrorChanges {
    $changes = New-Object System.Collections.Generic.List[object]
    Get-ChildItem -LiteralPath $DevDir -Recurse -Force -File | ForEach-Object {
        $relative = $_.FullName.Substring($DevDir.Length).TrimStart('\', '/').Replace('\', '/')
        if (-not (Test-ExcludedPath $relative)) {
            $destination = Join-Path $RepoDir ($relative.Replace('/', '\'))
            $different = $true
            if (Test-Path -LiteralPath $destination -PathType Leaf) {
                $sourceHash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
                $destinationHash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
                $different = $sourceHash -ne $destinationHash
            }
            if ($different) {
                $changes.Add([pscustomobject]@{ RelativePath = $relative; Source = $_.FullName; Destination = $destination; Length = $_.Length })
            }
        }
    }
    return @($changes | Sort-Object RelativePath)
}

function Invoke-PublishOnce {
    param([switch]$AsDryRun)
    try {
        Assert-PublishPreconditions
    } catch {
        Write-Host $_.Exception.Message
        return 1
    }

    $changes = @(Get-MirrorChanges)
    $dirtyRepo = @((Invoke-Git status --porcelain) | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })
    if ($changes.Count -eq 0 -and $dirtyRepo.Count -eq 0) {
        Write-Host "[OK] Repository is already up-to-date and clean."
        return 0
    }

    $label = if ($AsDryRun) { "[DRY-RUN] Would copy" } else { "[MIRROR] Copying" }
    Write-Host "$label $($changes.Count) allowed file(s); repository-only files are preserved:"
    foreach ($change in $changes) {
        Write-Host ("  - {0} ({1} bytes)" -f $change.RelativePath, $change.Length)
    }

    if ($AsDryRun) {
        $excludedCount = @(Get-ChildItem -LiteralPath $DevDir -Recurse -Force -File | Where-Object {
            $rel = $_.FullName.Substring($DevDir.Length).TrimStart('\', '/').Replace('\', '/')
            Test-ExcludedPath $rel
        }).Count
        Write-Host "[DRY-RUN] No files copied, staged, committed, or pushed. Excluded source files skipped: $excludedCount."
        return 0
    }

    foreach ($change in $changes) {
        $parent = Split-Path -Parent $change.Destination
        if (-not (Test-Path -LiteralPath $parent)) { $null = New-Item -ItemType Directory -Path $parent -Force }
        Copy-Item -LiteralPath $change.Source -Destination $change.Destination -Force
    }

    $null = Invoke-Git add -A
    if ($script:GitExitCode -ne 0) {
        Write-Host "[ERROR] git add -A failed."
        return 1
    }
    if (-not (Test-StagedGate)) { return 1 }

    $staged = @(Invoke-Git diff --cached --name-only)
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] Could not inspect staged changes."; return 1 }
    $staged = @($staged | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })
    if ($staged.Count -eq 0) { Write-Output "[OK] Nothing to publish."; return 0 }

    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $commitOutput = @(Invoke-Git commit -m "publish: sync verified dev updates ($stamp)")
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git commit failed: $($commitOutput -join ' ')"; return 1 }

    $pushOutput = @(Invoke-Git push $Remote $Branch)
    if ($script:GitExitCode -ne 0) { Write-Output "[ERROR] git push $Remote $Branch failed: $($pushOutput -join ' ')"; return 1 }
    Write-Host "[OK] Published $($staged.Count) staged file(s) to $Remote/$Branch."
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

function Stop-PublishWatcher {
    $lockPid = Get-LockPid
    if ($lockPid -gt 0 -and $lockPid -ne $PID -and (Test-ProcessAlive $lockPid)) {
        Stop-Process -Id $lockPid -Force -ErrorAction Stop
        Write-Host "[OK] Stopped publish watcher PID $lockPid."
    } elseif ($lockPid -eq $PID) {
        Write-Host "[WARN] Lock points to the current process; not stopping itself."
    } else {
        Write-Host "[OK] No active publish watcher found."
    }
    Remove-Item -LiteralPath $LockPath -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] Publish watcher lock removed."
    return 0
}

function Start-PublishWatcher {
    $existingPid = Get-LockPid
    if ($existingPid -gt 0 -and (Test-ProcessAlive $existingPid)) {
        Write-Host "[BLOCKED] Publish watcher already running as PID $existingPid."
        return 1
    }
    if ($DebounceSec -lt 1) { Write-Output "[BLOCKED] DebounceSec must be at least 1."; return 1 }

    $watcher = $null
    $subscriptions = @()
    try {
        Set-Content -LiteralPath $LockPath -Value $PID -Encoding ASCII
        $watcher = New-Object System.IO.FileSystemWatcher
        $watcher.Path = $DevDir
        $watcher.IncludeSubdirectories = $true
        $watcher.NotifyFilter = [System.IO.NotifyFilters]'FileName, DirectoryName, LastWrite, Size'
        $watcher.EnableRaisingEvents = $true
        foreach ($eventName in @('Changed', 'Created', 'Deleted', 'Renamed')) {
            $sourceId = "OnpenCnode.Publish.$PID.$eventName"
            $subscriptions += Register-ObjectEvent -InputObject $watcher -EventName $eventName -SourceIdentifier $sourceId
        }
        Write-Host "[WATCH] Monitoring '$DevDir' with ${DebounceSec}s debounce (PID $PID)."
        $lastRelevantEvent = [datetime]::MinValue
        $pending = $false
        while ($true) {
            $event = Wait-Event -Timeout 2
            while ($null -ne $event) {
                $fullPath = [string]$event.SourceEventArgs.FullPath
                if ($fullPath.StartsWith($DevDir, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $relative = $fullPath.Substring($DevDir.Length).TrimStart('\', '/').Replace('\', '/')
                    if (-not (Test-ExcludedPath $relative)) {
                        $pending = $true
                        $lastRelevantEvent = Get-Date
                    }
                }
                Remove-Event -EventIdentifier $event.EventIdentifier -ErrorAction SilentlyContinue
                $event = Get-Event | Select-Object -First 1
            }
            if ($pending -and ((Get-Date) - $lastRelevantEvent).TotalSeconds -ge $DebounceSec) {
                $pending = $false
                Write-Host "[WATCH] Debounce complete; running safe publish."
                $result = Invoke-PublishOnce
                if ($result -ne 0) { Write-Output "[WATCH] Publish attempt blocked/failed; watcher remains active." }
            }
        }
    } finally {
        foreach ($subscription in $subscriptions) {
            Unregister-Event -SubscriptionId $subscription.Id -ErrorAction SilentlyContinue
        }
        Get-Event | Where-Object { $_.SourceIdentifier -like "OnpenCnode.Publish.$PID.*" } | Remove-Event -ErrorAction SilentlyContinue
        if ($null -ne $watcher) {
            $watcher.EnableRaisingEvents = $false
            $watcher.Dispose()
        }
        Remove-Item -LiteralPath $LockPath -Force -ErrorAction SilentlyContinue
        Write-Host "[WATCH] Publisher stopped; events disposed and lock removed."
    }
}

if ($TestSecretGate) {
    if ([string]::IsNullOrWhiteSpace($TestPath)) { Write-Output "[ERROR] -TestPath is required with -TestSecretGate."; exit 2 }
    $blocked = Test-SecretContent -RelPath $TestPath -Content $TestContent
    if ($blocked) { Write-Output "[BLOCKED] Secret-gate test blocked '$TestPath'."; exit 1 }
    Write-Host "[OK] Secret-gate test allowed '$TestPath'."
    exit 0
}

if ($StopWatch) { exit (Stop-PublishWatcher) }
if ($Watch) { exit (Start-PublishWatcher) }
if ($DryRun) { exit (Invoke-PublishOnce -AsDryRun) }
if (-not $Auto) { $Auto = $true }
if ($Auto) { exit (Invoke-PublishOnce) }
