$ErrorActionPreference = "Stop"
$RemoteHost = "nvidia@192.168.137.66"
$KeyPath = Join-Path $env:USERPROFILE ".ssh\id_ed25519_agriguard"

if (!(Test-Path $KeyPath)) {
    New-Item -ItemType Directory -Path (Split-Path $KeyPath -Parent) -Force | Out-Null
    & ssh-keygen.exe -q -t ed25519 -f $KeyPath -N '""'
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create SSH key"
    }
}

$PublicKey = (Get-Content -Raw "$KeyPath.pub").Trim()
$EncodedKey = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($PublicKey))
ssh $RemoteHost "umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys; echo $EncodedKey | base64 -d >> ~/.ssh/authorized_keys; printf '\n' >> ~/.ssh/authorized_keys; sort -u ~/.ssh/authorized_keys -o ~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install SSH key on Jetson"
}

$SshConfig = Join-Path $env:USERPROFILE ".ssh\config"
$Entry = @"

Host 192.168.137.66 agriguard-jetson
    HostName 192.168.137.66
    User nvidia
    IdentityFile ~/.ssh/id_ed25519_agriguard
    IdentitiesOnly yes
"@
if (!(Test-Path $SshConfig) -or !(Select-String -Quiet -Path $SshConfig -Pattern 'Host 192\.168\.137\.66 agriguard-jetson')) {
    Add-Content -LiteralPath $SshConfig -Value $Entry
}

ssh $RemoteHost "echo SSH key authentication configured"
if ($LASTEXITCODE -ne 0) {
    throw "SSH key verification failed"
}
