$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Source = Join-Path $Root "AgriGuard_setup_kit"
$Sync = Join-Path $Root "sync_to_jetson.ps1"
$Watcher = New-Object System.IO.FileSystemWatcher $Source
$Watcher.IncludeSubdirectories = $true
$Watcher.NotifyFilter = [System.IO.NotifyFilters]::FileName `
    -bor [System.IO.NotifyFilters]::LastWrite `
    -bor [System.IO.NotifyFilters]::DirectoryName
$Watcher.EnableRaisingEvents = $true
$Timer = New-Object System.Timers.Timer 1000
$Timer.AutoReset = $false
$Syncing = $false

$ScheduleSync = {
    $Timer.Stop()
    $Timer.Start()
}

$RunSync = {
    if ($Syncing) { return }
    $Syncing = $true
    try {
        & $Sync
    } catch {
        Write-Host "Jetson sync failed: $($_.Exception.Message)" -ForegroundColor Red
    } finally {
        $Syncing = $false
    }
}

Register-ObjectEvent $Watcher Changed -Action $ScheduleSync | Out-Null
Register-ObjectEvent $Watcher Created -Action $ScheduleSync | Out-Null
Register-ObjectEvent $Watcher Renamed -Action $ScheduleSync | Out-Null
Register-ObjectEvent $Timer Elapsed -Action $RunSync | Out-Null

Write-Host "Watching $Source. Changed files sync automatically to nvidia@192.168.137.66."
Write-Host "Use SSH-key authentication to avoid password prompts. Press Ctrl+C to stop."

& $Sync
try {
    while ($true) { Start-Sleep -Seconds 1 }
} finally {
    $Watcher.EnableRaisingEvents = $false
    $Watcher.Dispose()
    $Timer.Dispose()
}
