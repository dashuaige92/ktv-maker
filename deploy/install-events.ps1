param(
    [Parameter(Mandatory)][string]$Server,
    [Parameter(Mandatory)][guid]$Thread
)
$ErrorActionPreference = 'Stop'
if ($Server -notmatch '^[a-zA-Z0-9_.-]+@[a-zA-Z0-9.-]+$') { throw 'Specify user@host' }
$root = Split-Path $PSScriptRoot
$python = (Resolve-Path "$root/.venv/Scripts/pythonw.exe").Path
$action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $root -Argument "-X utf8 notify_codex.py $Server $Thread"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$options = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 35)
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'KTV Maker Incident Relay' -Principal $principal -Action $action -Trigger $trigger -Settings $options -Force
