param(
    [Parameter(Mandatory)][string]$Server,
    [string]$Identity = "$HOME/.ssh/ktv-oracle",
    [string]$KnownHosts = "$HOME/.ssh/ktv-oracle.pending"
)
$ErrorActionPreference = 'Stop'
if ($Server -notmatch '^[a-zA-Z0-9_.-]+@[a-zA-Z0-9.-]+$') { throw 'Expected user@host' }
ssh.exe -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$KnownHosts" -o IdentitiesOnly=yes -i $Identity $Server 'cd ktv-maker && .venv/bin/python inference_usage.py'
if ($LASTEXITCODE) { throw 'Status check failed' }
