[CmdletBinding()]
param([switch]$OpenExplorer, [switch]$OpenStorage)
. (Join-Path $PSScriptRoot 'PortableKVM.Common.ps1')
. (Join-Path $PSScriptRoot 'PortableKVM.Mount.ps1')
Assert-KvmOrdinaryUser
$appRoot = Get-KvmRoot
$profilePath = Join-Path $appRoot 'profile.dpapi'
if (-not (Test-Path -LiteralPath $profilePath)) { throw 'Portable KVM is not paired. Run Connect-Windows.cmd first.' }
Initialize-KvmDirectories $appRoot
$mutexId = 'Local\PortableKVM-' + (Get-KvmStableId ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value))
$created = $false
$mutex = New-Object Threading.Mutex($true, $mutexId, [ref]$created)
if (-not $created) {
    $mutex.Dispose()
    $profile = Read-KvmProtectedJson $profilePath
    if ($OpenExplorer -and $profile.drive) { Start-Process explorer.exe -ArgumentList ([string]$profile.drive + '\') }
    if ($OpenStorage) { Write-KvmJson (Join-Path $appRoot 'runtime\open-storage.request') @{ requested = [DateTime]::UtcNow.ToString('o') } }
    exit 0
}
$profile = Read-KvmProtectedJson $profilePath
$hasDrive = @($profile.devices | Where-Object { Get-KvmProperty $_ 's3' }).Count -gt 0
$state = @{ schema = 1; supervisor = Get-KvmProcessRecord ([Diagnostics.Process]::GetCurrentProcess()); mount = $null; hosts = @(); phase = 'starting'; detail = ''; updated_utc = '' }
$hostProcesses = @{}
$mountProcess = $null
$nextMountAttempt = [DateTime]::MinValue
$mountFailures = 0
$nextHostAttempt = @{}
$stopPath = Join-Path $appRoot 'runtime\stop.request'
$openPath = Join-Path $appRoot 'runtime\open-storage.request'
try {
    # A previous killed supervisor may have left its workers alive. Reattach only to recorded exact processes.
    $statusPath = Join-Path $appRoot 'runtime\status.json'
    if (Test-Path -LiteralPath $statusPath) {
        try {
            $previous = Read-KvmJson $statusPath
            $previousMount = Get-KvmProperty $previous 'mount'
            if ($null -ne $previousMount) {
                $mountProcess = Get-KvmOwnedProcess (Get-KvmProperty $previousMount 'process')
                if ($null -ne $mountProcess) { $state.mount = @{ drive = [string]$profile.drive; process = Get-KvmProcessRecord $mountProcess; status = 'running'; mode = Get-KvmProperty $previousMount 'mode' 'unknown'; read_only = Get-KvmProperty $previousMount 'read_only' $null } }
            }
            foreach ($hostEntry in @(Get-KvmProperty $previous 'hosts' @())) {
                $owned = Get-KvmOwnedProcess (Get-KvmProperty $hostEntry 'process')
                if ($null -ne $owned) { $hostProcesses[[string]$hostEntry.host_id] = $owned }
            }
        } catch { $state.detail = 'Previous worker status could not be read; current state will be rechecked.' }
    }
    while ($true) {
        if (Test-Path -LiteralPath $stopPath) {
            $state.phase = 'stopping'
            $record = if ($null -ne $mountProcess -and -not $mountProcess.HasExited) { Get-KvmProcessRecord $mountProcess } else { $null }
            if (Stop-KvmMountIfIdle $profile $record) {
                $hostsStopped = $true
                foreach ($device in @($profile.devices)) {
                    $hostConfig = Get-KvmProperty $device 'host'
                    if ($null -eq $hostConfig) { continue }
                    $hostProcess = $hostProcesses[[string]$hostConfig.host_id]
                    if ($null -ne $hostProcess -and -not (Stop-KvmHostBridgeIfIdle $appRoot $device $hostProcess)) { $hostsStopped = $false }
                }
                if ($hostsStopped) {
                    $state.phase = 'stopped'; $state.detail = ''; $state.mount = $null; $state.hosts = @()
                    Write-KvmStatus $appRoot $state
                    break
                }
            }
            $state.detail = 'Waiting for pending mount or host writes. Saved data is retained.'
            Write-KvmStatus $appRoot $state
            Start-Sleep -Seconds 2
            continue
        }
        if (!$hasDrive) {
            $state.phase = 'host-only'
            $state.mount = $null
        } elseif ($null -eq $mountProcess -or $mountProcess.HasExited) {
            if ([DateTime]::UtcNow -ge $nextMountAttempt) {
                try {
                    $profile.drive = Get-KvmDriveLetter ([string]$profile.drive)
                    $profile.rc.port = Get-KvmFreePort
                    Write-KvmProtectedJson $profilePath $profile
                    $mountProcess = Start-KvmMount $appRoot $profile
                    $mountPlan = Get-KvmMountPlan $profile
                    $state.mount = @{ drive = [string]$profile.drive; process = Get-KvmProcessRecord $mountProcess; status = 'starting'; mode = [string]$mountPlan.mode; read_only = [bool]$mountPlan.read_only }
                    $state.phase = 'connecting'; $state.detail = ''
                    $nextMountAttempt = [DateTime]::UtcNow.AddSeconds(5)
                    $mountFailures++
                } catch {
                    $state.phase = 'retrying'; $state.detail = 'The network drive could not start. See logs\mount.log.'
                    $nextMountAttempt = [DateTime]::UtcNow.AddSeconds([Math]::Min(60, 5 * [Math]::Max(1, $mountFailures)))
                    $mountFailures++
                }
            }
        } else {
            $driveReady = Test-Path -LiteralPath ([string]$profile.drive + '\')
            if ($driveReady) {
                $state.phase = 'running'; $state.mount.status = 'mounted'; $mountFailures = 0
                if ($OpenExplorer -and $profile.drive) { Start-Process explorer.exe -ArgumentList ([string]$profile.drive + '\'); $OpenExplorer = $false }
                if ($OpenStorage -or (Test-Path -LiteralPath $openPath)) {
                    $storageApp = Join-Path $appRoot 'bin\StorageApp.exe'
                    if (Test-Path -LiteralPath $storageApp) {
                        $origin = [string](Get-KvmProperty $profile 'storage_origin' 'https://storage.example.invalid')
                        $null = Start-KvmProcess $storageApp @('--mount-root', ([string]$profile.drive + '\'), '--origin', $origin) @{} -Visible
                    } else { Start-Process 'https://storage.example.invalid' }
                    $OpenStorage = $false
                    if (Test-Path -LiteralPath $openPath) { Remove-Item -LiteralPath $openPath -Force }
                }
            }
        }
        $hostStates = @()
        foreach ($device in @($profile.devices)) {
            $hostConfig = Get-KvmProperty $device 'host'
            if ($null -eq $hostConfig) { continue }
            $hostId = [string]$hostConfig.host_id
            $hostProcess = $hostProcesses[$hostId]
            $adapter = Get-KvmUsbAdapter $hostConfig
            $hostState = @{ host_id = $hostId; status = 'usb-disconnected'; process = $null }
            if ($null -eq $adapter) {
                if ($null -ne $hostProcess -and -not (Stop-KvmHostBridgeIfIdle $appRoot $device $hostProcess)) {
                    $hostState.status = 'draining'; $hostState.process = Get-KvmProcessRecord $hostProcess
                } else { $hostProcesses.Remove($hostId) }
            } else {
                if (($null -eq $hostProcess -or $hostProcess.HasExited) -and (-not $nextHostAttempt.ContainsKey($hostId) -or [DateTime]::UtcNow -ge $nextHostAttempt[$hostId])) {
                    try {
                        $hostProcess = Start-KvmHostBridge $appRoot $device
                        if ($null -ne $hostProcess) { $hostProcesses[$hostId] = $hostProcess }
                    } catch { $hostState.status = 'bridge-error' }
                    $nextHostAttempt[$hostId] = [DateTime]::UtcNow.AddSeconds(15)
                }
                if ($null -ne $hostProcess -and -not $hostProcess.HasExited) {
                    $hostState.status = 'running'; $hostState.process = Get-KvmProcessRecord $hostProcess
                } elseif ($hostState.status -ne 'bridge-error') { $hostState.status = 'retrying' }
            }
            $hostStates += $hostState
        }
        $state.hosts = $hostStates
        Write-KvmStatus $appRoot $state
        Start-Sleep -Seconds 3
    }
} catch {
    $state.phase = 'supervisor-error'; $state.detail = 'Connector supervision stopped; existing upload data remains in the private cache.'
    Write-KvmStatus $appRoot $state
    throw
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
