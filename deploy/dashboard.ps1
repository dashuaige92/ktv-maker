param([Parameter(Mandatory)][string]$Server)
$ErrorActionPreference='Stop'
if ($Server -notmatch '^[a-zA-Z0-9_.-]+@[a-zA-Z0-9.-]+$') { throw 'Expected user@host' }
$ssh="$env:SystemRoot\System32\OpenSSH\ssh.exe"
$argsList="-NT -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/ktv-oracle.pending -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 -o ServerAliveCountMax=2 -o ConnectTimeout=10 -i ~/.ssh/ktv-dashboard -L 127.0.0.1:8765:127.0.0.1:8765 $Server"
$root=Split-Path $PSScriptRoot
$python=(Resolve-Path "$root/.venv/Scripts/pythonw.exe").Path
$action=New-ScheduledTaskAction -Execute $python -WorkingDirectory $root -Argument "deploy/tunnel.py `"$ssh`" $argsList"
$trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$login=New-ScheduledTaskTrigger -AtLogOn -User $user
$config=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden
$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'KTV Maker Dashboard' -Action $action -Trigger @($trigger,$login) -Settings $config -Principal $principal -Force
Start-ScheduledTask 'KTV Maker Dashboard'
