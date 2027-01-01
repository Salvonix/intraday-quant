<#
.SYNOPSIS
    Take SPY and QQQ option-chain snapshots on this PC and push them to the data branch.

.DESCRIPTION
    GitHub runs scheduled workflows late or not at all when it is busy, and a missed chain snapshot
    cannot be downloaded later. This script does the chains part of the "Collect market data" workflow
    from your own PC; Windows Task Scheduler runs it every 10 minutes (scripts/install_local_collector.ps1).

    Each run:
      1. asks the collector whether the New York session is open (with its 15-minute grace); if not,
         it stops at once and writes nothing (no log line, no network);
      2. updates the data-branch worktree from GitHub (git pull --rebase --autostash), so it sees
         snapshots the GitHub workflow took; changes you left uncommitted in the worktree (a backfill
         in progress, say) are set aside during the update and put back after, instead of blocking it;
      3. runs  python -m intraday.collect chains  (one snapshot per symbol if the last is 25 minutes old);
      4. commits new snapshots and pushes them, retrying after a rebase if GitHub's workflow pushed first.

    Bars stay with the GitHub workflow: its backfill already copes with skipped runs, and keeping bars
    there means this script and the workflow never write the same file.

    One-time setup (see the README):  git fetch origin data
                                      git worktree add ..\intraday-quant-data data

    The log goes to runs\local_collect_<year>-<month>.log in the repository (runs\ is ignored by git).

.PARAMETER Repo
    The intraday-quant repository. Default: the folder above this script.

.PARAMETER Store
    The data-branch worktree. Default: intraday-quant-data next to the repository.

.PARAMETER Python
    The Python with intraday-quant installed (and its collector extra). Default: the repository's .venv.

.PARAMETER AllBars
    Instead of chains: download the 1-minute bars of every session (night, pre-market, regular,
    after-hours) from OpenD for the last -Days days, store the finished New York days and push them
    (python -m intraday.collect allbars). Needs moomoo OpenD running and logged in. Runs once a day.

.PARAMETER Days
    With -AllBars: how many days back to download (default 5; 60 for the first backfill).

.PARAMETER Force
    Take a snapshot now even if the market is closed or the last snapshot is recent (for testing).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\local_collect.ps1 -Force
#>
param(
    [string]$Repo = (Split-Path -Parent $PSScriptRoot),
    [string]$Store = "",
    [string]$Python = "",
    [switch]$Force,
    [switch]$AllBars,
    [int]$Days = 5
)

# Native commands (git, python) write progress to stderr; "Stop" would turn that into errors in
# Windows PowerShell 5.1. Exit codes are checked instead.
$ErrorActionPreference = "Continue"

if (-not $Store) { $Store = Join-Path (Split-Path -Parent $Repo) "intraday-quant-data" }
if (-not $Python) { $Python = Join-Path $Repo ".venv\Scripts\python.exe" }

$LogDir = Join-Path $Repo "runs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir ("local_collect_{0:yyyy-MM}.log" -f (Get-Date))

function Write-Log([string]$Message) {
    $line = "{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $Message
    Add-Content -Path $Log -Value $line -Encoding UTF8
    Write-Host $line
}

# Run git in the worktree; log its output; return its exit code.
function Invoke-StoreGit {
    $out = & git -C $Store @args 2>&1
    $code = $LASTEXITCODE
    foreach ($l in $out) { if ("$l".Trim()) { Write-Log "  git $($args[0]): $l" } }
    return $code
}

# ------------------------------------------------------------------ 1. is the market open?

if (-not (Test-Path $Python)) {
    Write-Log "error: Python not found at $Python (set -Python)"
    exit 1
}
$What = if ($AllBars) { "allbars" } else { "chains" }
if (-not $Force -and -not $AllBars) {
    & $Python -c "import sys, pandas as pd; from intraday.collect.chains import market_open; sys.exit(0 if market_open(pd.Timestamp.now(tz='UTC')) else 3)"
    if ($LASTEXITCODE -eq 3) { exit 0 }                    # closed: nothing to do, nothing to log
    if ($LASTEXITCODE -ne 0) {
        Write-Log "error: could not ask the collector whether the market is open (exit $LASTEXITCODE)"
        exit 1
    }
}

# ------------------------------------------------------------------ 2. update the worktree

if (-not (Test-Path (Join-Path $Store ".git"))) {
    Write-Log "error: no data-branch worktree at $Store. Run once in the repository:"
    Write-Log "         git fetch origin data; git worktree add ..\intraday-quant-data data"
    exit 1
}
if ((Invoke-StoreGit pull --rebase --autostash -q origin data) -ne 0) {
    Invoke-StoreGit rebase --abort | Out-Null
    Write-Log "error: could not update $Store from GitHub; nothing collected"
    Write-Log "         (git -C $Store status shows what is in the way)"
    exit 1
}
$pending = & git -C $Store status --porcelain -- . ":!$What" 2>$null
if ($pending) {
    Write-Log "note: $(@($pending).Count) uncommitted change(s) in $Store outside $What\ (left as they are; commit them when done)"
}

# ------------------------------------------------------------------ 3. collect

$cmd = @("-m", "intraday.collect", $What, "--root", $Store)
if ($AllBars) { $cmd += @("--days", "$Days") }
elseif ($Force) { $cmd += "--force" }
$out = & $Python @cmd 2>&1
$collected = $LASTEXITCODE
foreach ($l in $out) { if ("$l".Trim()) { Write-Log "  $l" } }
if ($collected -ne 0) { Write-Log "error: the $What collector failed (exit $collected)" }

# ------------------------------------------------------------------ 4. commit and push

if (-not (Test-Path (Join-Path $Store $What))) { exit $collected }
Invoke-StoreGit add $What | Out-Null
& git -C $Store diff --cached --quiet
if ($LASTEXITCODE -eq 0) { exit $collected }               # no new snapshot

$stamp = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mmZ")
if ((Invoke-StoreGit commit -q -m "data: $What $stamp (local)") -ne 0) {
    Write-Log "error: commit failed"
    exit 1
}
for ($attempt = 1; $attempt -le 4; $attempt++) {
    if ((Invoke-StoreGit push -q origin data) -eq 0) {
        Write-Log "pushed $What $stamp"
        exit $collected
    }
    # GitHub's workflow pushed in between: put this commit on top of it (different files, no conflict).
    Write-Log "push rejected (attempt $attempt); rebasing on the latest data branch"
    Start-Sleep -Seconds (5 * $attempt)
    if ((Invoke-StoreGit pull --rebase --autostash -q origin data) -ne 0) {
        Invoke-StoreGit rebase --abort | Out-Null
    }
}
Write-Log "error: could not push; the snapshot is committed in $Store and goes out with the next run"
exit 1
