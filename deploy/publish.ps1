param(
    [Parameter(Mandatory)][string]$Message,
    [Parameter(Mandatory)][string]$Server,
    [string]$Identity = "$HOME/.ssh/ktv-oracle",
    [string]$KnownHosts = "$HOME/.ssh/ktv-oracle.pending"
)
#Requires -Version 7.4
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Join-Path $PSScriptRoot '..')
if (git diff --name-only) { throw 'Review and stage remaining tracked changes before publishing' }
if (git ls-files --others --exclude-standard) { throw 'Review untracked files before publishing' }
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
$deploy = "cd ktv-maker && git fetch -q origin main && git diff --quiet HEAD && " +
          "git cat-file -e ${sha}:deploy/release.sh && " +
          "git show ${sha}:deploy/release.sh | bash -se -- $sha"
ssh.exe -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$KnownHosts" -o IdentitiesOnly=yes -i $Identity $Server $deploy
if ($LASTEXITCODE -ne 0) { throw 'Deployment failed. Check the VM and retry the same revision.' }
