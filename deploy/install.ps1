<#
Installs base's services on Windows for the current user: running now and at every logon, restarted if they stop.

    powershell -ExecutionPolicy Bypass -File deploy\install.ps1 hub node tunnel
    (any of them: the hub's computer runs the three, another Windows computer only node)

One Task Scheduler task, "base", runs `base serve <them>` with the repository's pythonw.exe, so without a window;
base serve starts each service without one either, starts it again when it stops, and logs it in
<state>\logs\<what>.log (~\.local\state\base\logs). Running this again replaces the task and restarts the services
(after `git pull; uv sync`, for instance). To remove them: Unregister-ScheduledTask base; stopping the task stops them.

As on Linux and macOS, the configuration folder found now is written into the task. ASCII only: Windows PowerShell
5.1 reads a script without a BOM in the ANSI code page.
#>
param(
    [Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)]
    [ValidateSet('hub', 'node', 'tunnel')]
    [string[]]$What
)
$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $HOME '.local\bin\uv.exe' }
if (-not (Test-Path $uv)) { throw 'uv is not installed (https://docs.astral.sh/uv/)' }
$pythonw = Join-Path $repo '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "$pythonw is missing: run uv sync in $repo first" }
# no double quotes in it: Windows PowerShell 5.1 drops them from a program's arguments
$found = & $uv --directory $repo run python -c 'from base.config import config_dir, state_dir; print(config_dir()); print(state_dir() / ''logs'')'
if ($LASTEXITCODE -ne 0) { throw 'could not find base''s configuration folder' }
$conf, $logs = @($found)[0].Trim(), @($found)[1].Trim()

foreach ($w in $What) {
    if ($w -eq 'tunnel') {
        if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) { throw 'cloudflared is not installed' }
        if (-not (Test-Path (Join-Path $HOME '.cloudflared\base.yml'))) {
            throw 'missing ~\.cloudflared\base.yml (see deploy\cloudflared-base.example.yml)'
        }
    } elseif (-not (Test-Path (Join-Path $conf "$w.toml"))) {
        throw "missing $conf\$w.toml (see config\$w.example.toml)"
    }
}

$me = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $repo `
    -Argument ("-m base serve --config `"$conf`" " + ($What -join ' '))
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
# no time limit, started again if it fails, on battery too, one at a time
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited

# The running one stopped first, and its services with it, so the new one is not turned away by its lock.
if (Get-ScheduledTask -TaskName base -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName base
    for ($i = 0; $i -lt 20 -and (Get-ScheduledTask -TaskName base).State -eq 'Running'; $i++) { Start-Sleep -Milliseconds 500 }
    Start-Sleep -Seconds 2
}
Register-ScheduledTask -TaskName base -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description ("base: " + ($What -join ', ') + " (deploy\install.ps1 in $repo)") -Force | Out-Null
Start-ScheduledTask -TaskName base
Write-Host ("base: " + ($What -join ', ') + " started, and at every logon (task 'base'; logs in $logs)")
