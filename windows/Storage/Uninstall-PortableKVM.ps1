[CmdletBinding()]
param([switch]$RemoveCredentials)
. (Join-Path $PSScriptRoot 'PortableKVM.Common.ps1')
Assert-KvmOrdinaryUser
$appRoot = Get-KvmRoot
$statusPath = Join-Path $appRoot 'runtime\status.json'
$profilePath = Join-Path $appRoot 'profile.dpapi'
if (Test-Path -LiteralPath $statusPath) {
    $status = Read-KvmJson $statusPath
    $supervisor = Get-KvmOwnedProcess (Get-KvmProperty $status 'supervisor')
    $stopPath = Join-Path $appRoot 'runtime\stop.request'
    if ($null -ne $supervisor) {
        Write-KvmJson $stopPath @{ purpose = 'uninstall'; requested_utc = [DateTime]::UtcNow.ToString('o') }
        if (-not $supervisor.WaitForExit(30000)) {
            Remove-Item -LiteralPath $stopPath -Force -ErrorAction SilentlyContinue
            throw 'Pending writes remain. Let uploads finish before uninstalling. Files and the connector have been preserved.'
        }
    } else {
        $mount = Get-KvmProperty $status 'mount'
        if ($null -ne $mount -and $null -ne (Get-KvmOwnedProcess (Get-KvmProperty $mount 'process'))) {
            if (-not (Test-Path -LiteralPath $profilePath)) { throw 'The running mount has no readable profile; do not remove its cache.' }
            $profile = Read-KvmProtectedJson $profilePath
            if (-not (Stop-KvmMountIfIdle $profile (Get-KvmProperty $mount 'process'))) { throw 'The mount still has pending writes. Uninstall was stopped.' }
        }
        foreach ($entry in @(Get-KvmProperty $status 'hosts' @())) {
            $process = Get-KvmOwnedProcess (Get-KvmProperty $entry 'process')
            if ($null -ne $process) {
                if (-not (Test-Path -LiteralPath $profilePath)) { throw 'The host bridge has no readable profile; files and keys were retained.' }
                $profile = Read-KvmProtectedJson $profilePath
                $devices = @($profile.devices | Where-Object { $null -ne (Get-KvmProperty $_ 'host') -and [string]$_.host.host_id -eq [string]$entry.host_id })
                if ($devices.Count -ne 1 -or -not (Stop-KvmHostBridgeIfIdle $appRoot $devices[0] $process)) { throw 'The host bridge has not drained yet. Retry uninstall after its active transfer finishes.' }
            }
        }
    }
}
$manifestPath = Join-Path $appRoot 'manifest.json'
if (Test-Path -LiteralPath $manifestPath) {
    $manifest = Read-KvmJson $manifestPath
    $rules = @(Get-KvmProperty $manifest 'firewall_rules' @())
    if ($rules.Count -gt 0) {
        $requestPath = Join-Path $appRoot 'runtime\system-uninstall.json'
        $resultPath = Join-Path $appRoot 'runtime\system-uninstall-result.json'
        if (Test-Path -LiteralPath $resultPath) { Remove-Item -LiteralPath $resultPath -Force }
        Write-KvmJson $requestPath @{ action = 'uninstall'; firewall_rules = $rules; result_path = $resultPath }
        $arguments = @('-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', (Join-Path $appRoot 'scripts\Install-PortableKVM.ps1'), '-SystemPhase', '-RequestPath', $requestPath)
        $null = Start-Process -FilePath (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') -ArgumentList (($arguments | ForEach-Object { ConvertTo-KvmProcessArgument $_ }) -join ' ') -Verb RunAs -Wait -PassThru
        if (-not (Test-Path -LiteralPath $resultPath) -or -not (Read-KvmJson $resultPath).ok) { throw 'Windows did not remove the scoped USB firewall rules. Uninstall is incomplete.' }
    }
}
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'Portable KVM.lnk'
if (Test-Path -LiteralPath $startupLink) { Remove-Item -LiteralPath $startupLink -Force }
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Portable KVM'
foreach ($name in @('KVM.lnk', 'KVM Storage.lnk')) {
    $path = Join-Path $menu $name
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
}
if ($RemoveCredentials) {
    if (Test-Path -LiteralPath $profilePath) { Remove-Item -LiteralPath $profilePath -Force }
    Get-ChildItem -LiteralPath (Join-Path $appRoot 'runtime') -Filter 'host-*.dpapi' -File -ErrorAction SilentlyContinue | Remove-Item -Force
    Write-Output 'Connection credentials were removed from the active profile. Revoke the device connection in Storage to invalidate copied credentials and previous backups.'
}
Write-Output 'KVM is disconnected and automatic startup is disabled. Local caches, previous builds, and staged transfers have been retained for recovery. The shared WinFsp driver was not removed.'
