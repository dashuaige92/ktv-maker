param(
    [Parameter(Mandatory)][string]$Message,
    [Parameter(Mandatory)][string]$Server,
    [string]$Identity = "$HOME/.ssh/ktv-oracle",
    [string]$KnownHosts = "$HOME/.ssh/ktv-oracle.pending"
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Join-Path $PSScriptRoot '..')
$python = '.venv/Scripts/python.exe'
& $python -X utf8 -c "import batch, playlist_worker, upload, split, align"
if (Test-Path tests) { & $python -X utf8 -m unittest discover -s tests }
$staged = git diff --cached --name-only
if ($staged) {
    if ($staged -match '(^|/)(work/|secrets/|\.env|.*\.(pem|key|mp4|flac|m4a)$)') { throw 'Private file in staged changes' }
    git diff --cached --check
    git commit -m $Message
}
if (git status --porcelain) { throw 'Review and stage remaining changes before publishing' }
$sha = git rev-parse HEAD
git push origin HEAD:main
ssh.exe -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$KnownHosts" -o IdentitiesOnly=yes -i $Identity $Server "cd ktv-maker && bash deploy/release.sh $sha"
if ($LASTEXITCODE -ne 0) { throw 'Deployment failed. Check the VM and retry the same revision.' }
