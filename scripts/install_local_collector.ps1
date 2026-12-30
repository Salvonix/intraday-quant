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
$AllName = "intraday-quant allbars"

if ($Remove) {
    foreach ($n in @($Name, $AllName)) {
        if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $n -Confirm:$false
            Write-Host "Removed the scheduled task '$n'."
        }
    }
    return
}

$script = Join-Path $Repo "scripts\local_collect.ps1"
if (-not (Test-Path $script)) { throw "not found: $script" }

# Started through the venv's pythonw.exe (scripts\run_hidden.py), which shows no window at all;
# powershell.exe started directly by Task Scheduler flashes a console window on every run.
$pythonw = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$hidden = Join-Path $Repo "scripts\run_hidden.py"
function New-CollectorAction([string]$extra) {
    if ((Test-Path $pythonw) -and (Test-Path $hidden)) {
        $arguments = ("`"$hidden`" `"$script`" " + $extra).TrimEnd()
        return New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $Repo -Argument $arguments
    }
    Write-Warning "no ${pythonw}: the task will flash a PowerShell window when it runs"
    $arguments = ("-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`" " +
                  $extra).TrimEnd()
    return New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $Repo -Argument $arguments
}
$action = New-CollectorAction ""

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

# Once a day at 15:07 Tokyo, when the previous New York day is over (midnight New York is 14:00
# Tokyo in winter, 13:00 in summer): every session's 1-minute bars from OpenD, for the last 5 days.
$allAction = New-CollectorAction "-AllBars"
$allTrigger = New-ScheduledTaskTrigger -Daily -At "15:07"
$allSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $AllName -Action $allAction -Trigger $allTrigger -Settings $allSettings -Force `
    -Description "intraday-quant: every session's 1-minute bars from moomoo OpenD, pushed to the data branch" |
    Out-Null

Write-Host "Registered '$Name': every $EveryMinutes minutes, collecting only while the US market is open."
Write-Host "Registered '$AllName': daily at 15:07 (needs OpenD running then; catches up 5 days if missed)."
Write-Host "Run it now:  Start-ScheduledTask -TaskName '$Name'"
Write-Host "Log:         $(Join-Path $Repo 'runs')\local_collect_<year>-<month>.log"
