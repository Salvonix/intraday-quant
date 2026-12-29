<#
.SYNOPSIS
    Register (or remove) the Windows scheduled task that runs scripts\local_collect.ps1 every 10 minutes.

.DESCRIPTION
    The task runs all day, every day; local_collect.ps1 itself checks whether the New York session is
    open and exits at once otherwise, so the times follow US daylight saving and the NYSE holidays
    without any change here. In Tokyo the session is 23:30-06:00 (22:30-05:00 in US summer).

    The task runs as you, only while you are logged on (so git can use your saved GitHub sign-in),
    wakes the PC from sleep if Windows allows wake timers, and never runs two copies at once.

.PARAMETER Remove
    Delete the task.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_local_collector.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install_local_collector.ps1 -Remove
#>
param(
    [string]$Repo = (Split-Path -Parent $PSScriptRoot),
    [int]$EveryMinutes = 10,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$Name = "intraday-quant chains"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    Write-Host "Removed the scheduled task '$Name'."
    return
}

$script = Join-Path $Repo "scripts\local_collect.ps1"
if (-not (Test-Path $script)) { throw "not found: $script" }

$action = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $Repo `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""

# Daily at 00:02, repeated every 10 minutes for the whole day (a pattern that works in Windows
# PowerShell 5.1 as well as 7). Minute 2 keeps runs clear of the GitHub workflow's minute 4.
$trigger = New-ScheduledTaskTrigger -Daily -At "00:02"
$repeat = New-ScheduledTaskTrigger -Once -At "00:02" -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes) `
    -RepetitionDuration (New-TimeSpan -Hours 23 -Minutes 59)
$trigger.Repetition = $repeat.Repetition

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 8) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description "intraday-quant: SPY/QQQ option-chain snapshots while the US market is open, pushed to the data branch" |
    Out-Null

Write-Host "Registered '$Name': every $EveryMinutes minutes, collecting only while the US market is open."
Write-Host "Run it now:  Start-ScheduledTask -TaskName '$Name'"
Write-Host "Log:         $(Join-Path $Repo 'runs')\local_collect_<year>-<month>.log"
