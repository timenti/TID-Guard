$ErrorActionPreference = 'Stop'

$os = Get-CimInstance Win32_OperatingSystem
$volumes = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3 OR DriveType=5' |
    Select-Object DeviceID, DriveType, FileSystem, Size, FreeSpace)
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

$winRE = [ordered]@{ status = 'requires_elevation'; details = @() }
$encryption = [ordered]@{ status = 'requires_elevation'; protection = @() }
if ($elevated) {
    $output = @(& "$env:SystemRoot\System32\reagentc.exe" /info 2>&1)
    $winRE.status = if ($LASTEXITCODE -eq 0) { 'read' } else { "exit_$LASTEXITCODE" }
    $winRE.details = @($output | ForEach-Object { $_.ToString() } |
        Where-Object { $_ -match '^\s*[^:]+:\s+\S' } | Select-Object -First 2)
    try {
        $encryption.protection = @(Get-BitLockerVolume -ErrorAction Stop |
            Select-Object MountPoint, @{n='ProtectionStatus';e={$_.ProtectionStatus.ToString()}})
        $encryption.status = 'read'
    } catch {
        $encryption.status = 'unavailable'
    }
}

$events = [ordered]@{ status = 'read'; unexpected_shutdown = 0; kernel_power = 0; bugcheck = 0 }
try {
    $query = "*[System[TimeCreated[timediff(@SystemTime) <= 604800000] and ((EventID=6008 and Provider[@Name='EventLog']) or (EventID=41 and Provider[@Name='Microsoft-Windows-Kernel-Power']) or (EventID=1001 and Provider[@Name='Microsoft-Windows-WER-SystemErrorReporting']))]]"
    $matches = Get-WinEvent -LogName System -FilterXPath $query -ErrorAction Stop
    foreach ($event in $matches) {
        switch ($event.Id) {
            41 { $events.kernel_power++ }
            1001 { $events.bugcheck++ }
            6008 { $events.unexpected_shutdown++ }
        }
    }
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound,*') { $events.status = 'unavailable' }
}

[ordered]@{
    windows = $os | Select-Object Caption, Version, BuildNumber, OSArchitecture
    volumes = $volumes
    winre = $winRE
    bitlocker = $encryption
    system_events_last_7_days = $events
} | ConvertTo-Json -Depth 5
