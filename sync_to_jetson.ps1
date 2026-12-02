$Source = "C:\Users\antho\OneDrive\Desktop\AgriGuard_F34\AgriGuard_setup_kit"
$RemoteHost = "nvidia@192.168.137.66"
$RemoteRoot = "/home/nvidia/AgriGuard_setup_kit"

$Files = Get-ChildItem -LiteralPath $Source -Recurse -File |
    Where-Object {
        $_.FullName -notmatch '\\(?:\.git|\.venv|__pycache__|data|backend_backup)[^\\]*\\'
    }

$Cache = Join-Path $PSScriptRoot ".sync_to_jetson.cache.json"
$Previous = @{}
if (Test-Path $Cache) {
    try {
        $Cached = Get-Content $Cache -Raw | ConvertFrom-Json
        foreach ($Property in $Cached.PSObject.Properties) {
            $Previous[$Property.Name] = $Property.Value
        }
    } catch {
        $Previous = @{}
    }
}

$Current = @{}
$Changed = @()
foreach ($File in $Files) {
    $Relative = $File.FullName.Substring($Source.Length).TrimStart('\')
    $Hash = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash
    $Current[$Relative] = $Hash
    if ($Previous[$Relative] -ne $Hash) {
        $Changed += $File
    }
}

if ($Changed.Count -eq 0) {
    Write-Host "Jetson is already up to date."
    return
}

$TempRoot = Join-Path $env:TEMP ("agriguard-sync-" + [guid]::NewGuid().ToString("N"))
$Stage = Join-Path $TempRoot "stage"
$Archive = Join-Path $TempRoot "agriguard-changes.tar.gz"
New-Item -ItemType Directory -Path $Stage -Force | Out-Null
try {
    foreach ($File in $Changed) {
        $Relative = $File.FullName.Substring($Source.Length).TrimStart('\')
        $Target = Join-Path $Stage $Relative
        New-Item -ItemType Directory -Path (Split-Path $Target -Parent) -Force | Out-Null
        Copy-Item -LiteralPath $File.FullName -Destination $Target -Force
    }
    & tar.exe -czf $Archive -C $Stage .
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create update archive"
    }

    $RemoteArchive = "/tmp/agriguard-changes.tar.gz"
    scp $Archive "${RemoteHost}:${RemoteArchive}"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to transfer update archive"
    }
    ssh $RemoteHost "mkdir -p '$RemoteRoot' && tar -xzf '$RemoteArchive' -C '$RemoteRoot' && rm -f '$RemoteArchive'"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install update archive"
    }

    $Current | ConvertTo-Json -Depth 2 | Set-Content -LiteralPath $Cache -Encoding UTF8
    Write-Host "Synced $($Changed.Count) changed file(s) to Jetson in one batch."
} finally {
    Remove-Item -LiteralPath $TempRoot -Recurse -Force -ErrorAction SilentlyContinue
}
