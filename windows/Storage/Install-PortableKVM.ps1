[CmdletBinding()]
param(
    [string]$BundlePath,
    [object]$UsbDiskProfile,
    [object]$HostGrant,
    [scriptblock]$ShowCode,
    [switch]$ConsumeBundle,
    [switch]$NoStart,
    [switch]$NoAutostart,
    [switch]$LibraryOnly,
    [switch]$SystemPhase,
    [switch]$WithMonitors,
    [string]$MonitorTokenFile,
    [string]$InstallerSid,
    [string]$RequestPath
)
. (Join-Path $PSScriptRoot 'PortableKVM.Common.ps1')

function Test-KvmWinFsp {
    foreach ($key in @('HKLM:\SOFTWARE\WinFsp', 'HKLM:\SOFTWARE\WOW6432Node\WinFsp')) {
        $entry = Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue
        if ($null -ne $entry) {
            $directory = [string](Get-KvmProperty $entry 'InstallDir' '')
            if ($directory -and (Test-Path -LiteralPath (Join-Path $directory 'bin\winfsp-x64.dll'))) {
                $version = [Diagnostics.FileVersionInfo]::GetVersionInfo((Join-Path $directory 'bin\winfsp-x64.dll'))
                $installed = New-Object Version($version.FileMajorPart, $version.FileMinorPart, $version.FileBuildPart, $version.FilePrivatePart)
                if ($installed -ge [Version]'2.2.26323.0') { return $true }
            }
        }
    }
    return $false
}

function Get-KvmDependency($Spec, [string]$Name, [string]$Packages, [long]$ProgressSize=0, [string]$OfflineDirectory=(Join-Path $PSScriptRoot 'packages')) {
    $url = [string](Get-KvmProperty $Spec 'url' '')
    $uri = Assert-KvmHttpsUrl $url
    $expected = ([string](Get-KvmProperty $Spec 'sha256' '')).ToLowerInvariant()
    if ($expected -notmatch '^[a-f0-9]{64}$') { throw ('A pinned SHA-256 is required for ' + $Name + '.') }
    if ($Name -eq 'rclone') {
        if ($uri.Host -ne 'downloads.rclone.org' -and -not ($uri.Host -eq 'github.com' -and $uri.AbsolutePath.StartsWith('/rclone/rclone/releases/download/'))) { throw 'rclone must come from an official release URL.' }
        if ($uri.AbsolutePath -notmatch '/rclone-v[0-9.]+-windows-amd64\.zip$') { throw 'An exact rclone Windows AMD64 release is required.' }
    } elseif ($Name -eq 'winfsp') {
        if ($uri.Host -ne 'github.com' -or $uri.AbsolutePath -notmatch '^/winfsp/winfsp/releases/download/[^/]+/winfsp-[0-9.]+\.msi$') { throw 'WinFsp must come from an exact official MSI release URL.' }
    } else { throw 'Unknown dependency.' }
    $destination = Join-Path $Packages ($Name + '-' + $expected.Substring(0, 16) + [IO.Path]::GetExtension($uri.AbsolutePath))
    if (Test-Path -LiteralPath $destination) {
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant() -eq $expected) { return $destination }
        throw ('The cached ' + $Name + ' package failed verification. It was left in place for inspection.')
    }
    $partial = $destination + '.partial-' + [Guid]::NewGuid().ToString('N')
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try {
        $offline = Join-Path $OfflineDirectory ([IO.Path]::GetFileName($destination))
        $curl = Join-Path $env:WINDIR 'System32\curl.exe'
        if ([IO.File]::Exists($offline)) {
            # Verify the local copy below, just like an HTTPS download.
            [IO.File]::Copy($offline, $partial, $false)
        } elseif (Test-Path -LiteralPath $curl) {
            $download = Start-KvmProcess $curl @('--fail', '--location', '--retry', '2', '--connect-timeout', '10', '--max-time', '180', '--proto', '=https', '--proto-redir', '=https', '--silent', '--show-error', '--output', $partial, $url)
            if ($ProgressSize -gt 0) {
                while (!$download.WaitForExit(220)) {
                    if ([IO.File]::Exists($partial)) {
                        $bytes=([IO.FileInfo]::new($partial)).Length
                        [Console]::WriteLine('BYTES '+$Name+' '+[math]::Min(100,[int](100*$bytes/$ProgressSize)))
                    }
                }
            } else { $download.WaitForExit() }
            if ($download.ExitCode -ne 0) { throw ('The ' + $Name + ' download failed (curl exit ' + $download.ExitCode + ').') }
        } else {
            $client = New-Object Net.WebClient
            try { $client.DownloadFile($url, $partial) } finally { $client.Dispose() }
        }
        if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) { throw ('SHA-256 mismatch for ' + $Name + '.') }
        [IO.File]::Move($partial, $destination)
    } finally { if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force } }
    return $destination
}

function Install-KvmRclone([string]$Archive, [string]$Destination) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    $temporary = $Destination + '.new'
    try {
        $executables = @($zip.Entries | Where-Object { $_.FullName -match '(^|/)rclone\.exe$' })
        if ($executables.Count -ne 1 -or $executables[0].Length -gt 300MB) { throw 'Unexpected rclone archive contents.' }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($executables[0], $temporary, $true)
        if (Test-Path -LiteralPath $Destination) { [IO.File]::Replace($temporary, $Destination, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temporary, $Destination) }
    } finally {
        $zip.Dispose()
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
    }
}

function Stop-KvmForInstall([string]$Root) {
    $statusPath = Join-Path $Root 'runtime\status.json'
    if (-not (Test-Path -LiteralPath $statusPath)) { return }
    $status = Read-KvmJson $statusPath
    $supervisor = Get-KvmOwnedProcess (Get-KvmProperty $status 'supervisor')
    $mount = Get-KvmProperty $status 'mount'
    $profilePath = Join-Path $Root 'profile.dpapi'
    $profile = if (Test-Path -LiteralPath $profilePath) { Read-KvmProtectedJson $profilePath } else { $null }
    if ($null -ne $supervisor) {
        $request = Join-Path $Root 'runtime\stop.request'
        Write-KvmJson $request @{ purpose = 'install'; requested_utc = [DateTime]::UtcNow.ToString('o') }
        if (-not $supervisor.WaitForExit(30000)) {
            Remove-Item -LiteralPath $request -Force -ErrorAction SilentlyContinue
            throw 'KVM still has pending uploads or open writes. Close files and wait for uploads, then run setup again. The existing connector and cache have been preserved.'
        }
    } else {
        if ($null -ne $mount -and $null -ne (Get-KvmOwnedProcess (Get-KvmProperty $mount 'process'))) {
            if ($null -eq $profile -or -not (Stop-KvmMountIfIdle $profile (Get-KvmProperty $mount 'process'))) { throw 'The old KVM mount has pending writes. Restart it and finish uploads before updating.' }
        }
        foreach ($entry in @(Get-KvmProperty $status 'hosts' @())) {
            $process = Get-KvmOwnedProcess (Get-KvmProperty $entry 'process')
            if ($null -ne $process) { $process.Kill(); $null = $process.WaitForExit(3000) }
        }
    }
}

function New-KvmShortcut([string]$Path, [string]$Target, [string[]]$Arguments, [string]$Icon) {
    $shell = New-Object -ComObject WScript.Shell
    try {
        $shortcut = $shell.CreateShortcut($Path)
        $shortcut.TargetPath = $Target
        $shortcut.Arguments = (($Arguments | ForEach-Object { ConvertTo-KvmProcessArgument $_ }) -join ' ')
        $shortcut.WorkingDirectory = [IO.Path]::GetDirectoryName($Target)
        $shortcut.WindowStyle = 7
        $shortcut.Description = 'Portable KVM storage connector'
        if ($Icon) { $shortcut.IconLocation = $Icon }
        $shortcut.Save()
    } finally { $null = [Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
}

if ($LibraryOnly) { return }
if ($SystemPhase) {
    if (-not (Test-KvmAdministrator)) { throw 'The system phase requires administrator rights.' }
    if ($WithMonitors -and $InstallerSid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
        throw 'Use the same Windows account to approve the NanoKVM installation.'
    }
    if (-not $RequestPath) { throw 'Missing installation request.' }
    Assert-KvmNoReparsePath $RequestPath
    $request = Read-KvmJson $RequestPath
    $resultPath = [string]$request.result_path
    $result = @{ ok = $false; reboot_required = $false; error = '' }
    try {
        if ([string]$request.action -eq 'uninstall') {
            foreach ($rule in @($request.firewall_rules)) {
                if ([string]$rule -notmatch '^PortableKVM-[a-f0-9]{20}-[a-f0-9]{20}$') { throw 'Invalid firewall rule identifier.' }
                Get-NetFirewallRule -Name ([string]$rule) -ErrorAction SilentlyContinue | Remove-NetFirewallRule
            }
        } elseif ([string]$request.action -eq 'install') {
            if ($request.winfsp_path -and !(Test-KvmWinFsp)) {
                $msi = [string]$request.winfsp_path
                if ((Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash.ToLowerInvariant() -ne ([string]$request.winfsp_sha256).ToLowerInvariant()) { throw 'WinFsp package changed after download.' }
                $signature = Get-AuthenticodeSignature -LiteralPath $msi
                if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) { throw 'WinFsp Authenticode signature is not valid.' }
                $expectedSigner = [string](Get-KvmProperty $request 'winfsp_signer_thumbprint' '')
                if ($expectedSigner -and $signature.SignerCertificate.Thumbprint -ne $expectedSigner) { throw 'Unexpected WinFsp signer.' }
                # WinFsp's "Core" title belongs to Feature F.User, not "Core".
                # Default INSTALLLEVEL=1 selects F.Main and F.User only.
                $ownerRoot = [IO.Directory]::GetParent([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($RequestPath))).FullName
                $logDirectory = Join-Path $ownerRoot 'logs'
                if (-not [IO.Directory]::Exists($logDirectory)) { throw 'The protected installer log directory is missing.' }
                $msiLogPath = Join-Path $logDirectory ('winfsp-install-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 12) + '.log')
                Assert-KvmNoReparsePath $msiLogPath
                $result['winfsp_log'] = $msiLogPath
                $arguments = '/i ' + (ConvertTo-KvmProcessArgument $msi) + ' /qn /norestart /L*v ' + (ConvertTo-KvmProcessArgument $msiLogPath)
                $process = Start-Process -FilePath (Join-Path $env:WINDIR 'System32\msiexec.exe') -ArgumentList $arguments -Wait -PassThru
                if ($process.ExitCode -notin @(0, 3010, 1641)) { throw ('WinFsp installation returned ' + $process.ExitCode + '. See log: ' + $msiLogPath) }
                $result.reboot_required = $process.ExitCode -in @(3010, 1641)
                if (-not (Test-KvmWinFsp)) { throw 'WinFsp installation could not be verified.' }
            }
            foreach ($rule in @($request.firewall_rules)) {
                if ([string]$rule.name -notmatch '^PortableKVM-[a-f0-9]{20}-[a-f0-9]{20}$' -or [int]$rule.port -ne 28507) { throw 'Invalid firewall rule.' }
                if (-not (Test-Path -LiteralPath ([string]$rule.program))) { throw 'The USB bridge executable is missing.' }
                Get-NetFirewallRule -Name ([string]$rule.name) -ErrorAction SilentlyContinue | Remove-NetFirewallRule
                $null = New-NetFirewallRule -Name ([string]$rule.name) -DisplayName 'Portable KVM USB storage' -Group 'Portable KVM' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 28507 -Program ([string]$rule.program) -LocalAddress ([string]$rule.local_address) -RemoteAddress ([string]$rule.remote_address) -InterfaceAlias ([string]$rule.interface_alias) -Profile Any -EdgeTraversalPolicy Block
            }
            if ($WithMonitors) {
                $setup = Join-Path (Split-Path -Parent $PSScriptRoot) 'Install-WindowsPortable.ps1'
                if (Get-ScheduledTask -TaskName 'Timenti NanoKVM Monitor Capture' -ErrorAction SilentlyContinue) {
                    & $setup -Upgrade
                } else {
                    & $setup -TokenFile $MonitorTokenFile
                }
            }
        } else { throw 'Unknown system setup action.' }
        $result.ok = $true
    } catch { $result.error = $_.Exception.Message }
    Write-KvmJson $resultPath $result
    if (-not $result.ok) { exit 1 }
    exit 0
}

Assert-KvmOrdinaryUser
if (-not [Environment]::Is64BitOperatingSystem) { throw 'This connector package requires 64-bit Windows 10 or later.' }
if ($null -ne $HostGrant) {
    if (!$WithMonitors -or !$ShowCode -or $BundlePath -or $UsbDiskProfile -or !(Get-KvmProperty $HostGrant 'host') -or
        (Get-KvmProperty $HostGrant 'usb_drive') -or (Get-KvmProperty $HostGrant 's3')) { throw 'Invalid host grant.' }
    $bundle=$HostGrant
} elseif ($null -ne $UsbDiskProfile) {
    # TID Host passes the approved USB credential only in memory. A disk-only
    # connection cannot configure a bridge, export roots or install monitors.
    if ($WithMonitors -or $BundlePath -or $ConsumeBundle -or (Get-KvmProperty $UsbDiskProfile 'host') -or
        !$UsbDiskProfile.s3.usb_id -or $UsbDiskProfile.s3.endpoint -cne (Get-KvmUsbEndpoint $UsbDiskProfile) -or
        !(Get-KvmUsbAdapter (Get-KvmUsbLink $UsbDiskProfile))) { throw 'Invalid local disk profile.' }
    $bundle = $UsbDiskProfile
} else {
if (-not $BundlePath) {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object Windows.Forms.OpenFileDialog
    $picker.Title = 'Select the Windows connection file downloaded from KVM Storage'
    $picker.Filter = 'KVM connection (*.json)|*.json'
    try {
        if ($picker.ShowDialog() -ne [Windows.Forms.DialogResult]::OK) { exit 0 }
        $BundlePath = $picker.FileName
    } finally { $picker.Dispose() }
}
$BundlePath = [IO.Path]::GetFullPath($BundlePath)
Assert-KvmNoReparsePath $BundlePath
$bundle = Read-KvmJson $BundlePath
}
Assert-KvmBundle $bundle
$appRoot = Get-KvmRoot
Initialize-KvmDirectories $appRoot
$profilePath = Join-Path $appRoot 'profile.dpapi'
$oldProfile = if (Test-Path -LiteralPath $profilePath) { Read-KvmProtectedJson $profilePath } else { $null }
if ($UsbDiskProfile -and $null -ne $oldProfile) { throw 'An existing profile requires the update path.' }
$devices = @()
if ($WithMonitors) {
    # Never import a shared S3 key from a USB pairing package.
    $bundle.PSObject.Properties.Remove('s3')
    if ($null -ne $oldProfile) {
        $prior = @($oldProfile.devices | Where-Object { $_.device_id -eq $bundle.device_id })
        if ($prior.Count -eq 1 -and (Get-KvmProperty $prior[0] 's3')) {
            $bundle | Add-Member -NotePropertyName s3 -NotePropertyValue $prior[0].s3
            if ($HostGrant -and (Get-KvmProperty $prior[0] 'usb_drive')) {
                $bundle|Add-Member -NotePropertyName usb_drive -NotePropertyValue $prior[0].usb_drive
            }
        }
    }
}
if ($null -ne $oldProfile) { $devices = @($oldProfile.devices | Where-Object { [string]$_.device_id -ne [string]$bundle.device_id }) }
if (@($devices | Where-Object { [string]$_.label -eq [string]$bundle.label }).Count -gt 0) { throw 'Another device already uses this label. Give the new device a unique name in Storage.' }
$dependencies = Get-KvmProperty $bundle 'dependencies'
if ($null -eq $dependencies) { throw 'This pairing file has no pinned Windows dependencies.' }
$pairUsb = !$HostGrant -and !$UsbDiskProfile -and $null -ne (Get-KvmProperty $bundle 'usb_drive')
if ($pairUsb) {
    $bundle.PSObject.Properties.Remove('s3')
    if (@($devices | Where-Object { Get-KvmProperty $_ 's3' }).Count) { throw 'Another KVM drive is configured.' }
    if ($null -ne $oldProfile) {
        $prior = @($oldProfile.devices | Where-Object { $_.device_id -eq $bundle.device_id })
        if ($prior.Count -eq 1 -and (Get-KvmProperty (Get-KvmProperty $prior[0] 's3') 'usb_id') -and
            $prior[0].usb_drive.certificate -ceq $bundle.usb_drive.certificate) {
            $bundle | Add-Member -NotePropertyName s3 -NotePropertyValue $prior[0].s3
            if ($HostGrant -and (Get-KvmProperty $prior[0] 'usb_drive')) {
                $bundle|Add-Member -NotePropertyName usb_drive -NotePropertyValue $prior[0].usb_drive
            }
            $pairUsb = $false
        }
    }
}
$hasDrive = $pairUsb -or ($null -ne (Get-KvmProperty $bundle 's3')) -or @($devices | Where-Object { Get-KvmProperty $_ 's3' }).Count -gt 0
$winfspPath = ''
if ($hasDrive) {
    $rcloneArchive = Get-KvmDependency (Get-KvmProperty $dependencies 'rclone') 'rclone' (Join-Path $appRoot 'packages')
    if (-not (Test-KvmWinFsp)) { $winfspPath = Get-KvmDependency (Get-KvmProperty $dependencies 'winfsp') 'winfsp' (Join-Path $appRoot 'packages') }
}
$mountDrive = if (!$hasDrive) { '' } elseif ($null -ne $oldProfile -and $oldProfile.drive) { [string]$oldProfile.drive } else { Get-KvmDriveLetter }
$hostConfig = Get-KvmProperty $bundle 'host'
if ($WithMonitors -and (!$hostConfig -or !(Get-KvmUsbAdapter $hostConfig))) {
    throw 'The NanoKVM USB adapter is unavailable.'
}
if ($null -ne $hostConfig -and $null -eq (Get-KvmUsbAdapter $hostConfig) -and [bool](Get-KvmProperty $hostConfig 'export_optional' $false)) {
    if (!(Get-KvmProperty $bundle 's3')) { throw 'Connect NanoKVM USB before installing this host profile.' }
    $hostConfig = $null
    $bundle | Add-Member -NotePropertyName host -NotePropertyValue $null -Force
    Write-Output 'USB KVM is not attached to this PC. Installing the remote Explorer drive and Storage window. Run Connect Windows again with the USB cable attached to share this PC disks.'
}
if ($null -ne $hostConfig) {
    if ([bool](Get-KvmProperty $hostConfig 'export_auto' $false)) {
        $roots = @(Get-KvmApprovedRoots $mountDrive)
        if ($roots.Count -eq 0) { throw 'No ready local Windows disks can be shared.' }
        $hostConfig | Add-Member -NotePropertyName roots -NotePropertyValue $roots -Force
    } elseif (!$HostGrant -and !(Get-KvmProperty $hostConfig "tid_host" $false) -and @(Get-KvmProperty $hostConfig 'roots' @()).Count -eq 0) { throw 'The host pairing does not approve any Windows disks.' }
    foreach ($rootEntry in @($hostConfig.roots)) {
        if (-not [string](Get-KvmProperty $rootEntry 'volumeSerial' '')) { throw 'Each approved Windows root must include its volume identity.' }
        Assert-KvmNoReparsePath ([string]$rootEntry.path)
        if ([string]$rootEntry.path -notmatch '^[A-Za-z]:\\$' -or ([string]$rootEntry.path).Substring(0, 2) -eq $mountDrive) { throw 'Only approved local disk roots can be shared.' }
    }
    $usbAdapter = Get-KvmUsbAdapter $hostConfig
    if ($null -eq $usbAdapter) { throw 'Connect the KVM USB network cable before configuring Windows disk access.' }
    $hostConfig | Add-Member -NotePropertyName usb_interface_guid -NotePropertyValue ([string]$usbAdapter.InterfaceGuid) -Force
    if ($WithMonitors) {
        Add-Type -AssemblyName System.Windows.Forms
        $paths = @($hostConfig.roots | ForEach-Object { $_.path }) -join ', '
        $message = "Allow NanoKVM to access these Windows drives over USB? $paths`nStart at sign-in and extend the NanoKVM HDMI desktop automatically if duplicated?"
        if ($HostGrant) {
            # Exact selection confirmed in TID Host, then approved on the device.
        } elseif ($ShowCode) {
            & $ShowCode ('ROOTS '+(@($hostConfig.roots|ForEach-Object {$_.path.Substring(0,2)}) -join ' '))
        } elseif ([Windows.Forms.MessageBox]::Show($message, 'NanoKVM', 'OKCancel', 'Question') -ne 'OK') {
            throw 'Installation cancelled.'
        }
    }
    $excluded = @($appRoot, (Join-Path $env:LOCALAPPDATA 'TID Guard\Remote'))
    if ($hasDrive) { $excluded += ($mountDrive + '\') }
    $hostConfig | Add-Member -NotePropertyName exclude_paths -NotePropertyValue $excluded -Force
    $hostConfig | Add-Member -NotePropertyName state_directory -NotePropertyValue (Join-Path $appRoot ('runtime\host-' + (Get-KvmStableId ([string]$hostConfig.host_id)))) -Force
}
if ($pairUsb) {
    Connect-KvmUsbDrive $bundle $ShowCode
    Assert-KvmBundle $bundle
    if ($ShowCode) { & $ShowCode 'INSTALL' }
}
Stop-KvmForInstall $appRoot
$backup = Join-Path $appRoot ('previous\' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ'))
Protect-KvmDirectory $backup
foreach ($directory in @('bin', 'scripts')) {
    $source = Join-Path $appRoot $directory
    if (@(Get-ChildItem -LiteralPath $source -Force).Count -gt 0) { Copy-Item -LiteralPath $source -Destination (Join-Path $backup $directory) -Recurse }
}
if (Test-Path -LiteralPath $profilePath) { Copy-Item -LiteralPath $profilePath -Destination (Join-Path $backup 'profile.dpapi') }
try {
    if ($hasDrive) { Install-KvmRclone $rcloneArchive (Join-Path $appRoot 'bin\rclone.exe') }
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if ($null -ne $hostConfig) {
        $bridgeSource = Join-Path $PSScriptRoot 'HostBridge.cs'
        if (-not (Test-Path -LiteralPath $bridgeSource)) { throw 'HostBridge.cs is missing from this connector package.' }
        $compile = Start-KvmProcess $compiler @('/nologo', '/target:exe', '/platform:x64', '/optimize+', ('/out:' + (Join-Path $appRoot 'bin\KvmHostBridge.exe')), '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll', $bridgeSource)
        $compile.WaitForExit()
        if ($compile.ExitCode -ne 0) { throw 'The Windows USB bridge could not be built.' }
        $selfTestReceipt = Join-Path $appRoot 'runtime\host-bridge-self-test.json'
        $selfTestErrors = Join-Path $appRoot 'logs\host-bridge-self-test.log'
        $selfTest = Start-Process -FilePath (Join-Path $appRoot 'bin\KvmHostBridge.exe') -ArgumentList '--self-test' -NoNewWindow -Wait -PassThru -RedirectStandardOutput $selfTestReceipt -RedirectStandardError $selfTestErrors
        if ($selfTest.ExitCode -ne 0 -or -not (Read-KvmJson $selfTestReceipt).ok) { throw 'The USB bridge native filesystem checks failed. Setup stopped before requesting driver or firewall elevation.' }
    }
    $webviewBuilder = Join-Path $PSScriptRoot 'Build-StorageApp.ps1'
    $storageAppStatus = 'not-installed'
    if (Test-Path -LiteralPath $webviewBuilder) {
        try { & $webviewBuilder -OutputDirectory (Join-Path $appRoot 'bin'); $storageAppStatus = 'built' }
        catch { $storageAppStatus = 'unavailable'; Write-Warning 'The optional Storage desktop window is unavailable. The Explorer network drive will still be installed.' }
    }
    foreach ($file in Get-ChildItem -LiteralPath $PSScriptRoot -File | Where-Object { $_.Extension -in @('.ps1', '.cmd', '.md') }) {
        $destination = Join-Path $appRoot ('scripts\' + $file.Name)
        if (-not [string]::Equals($file.FullName, $destination, [StringComparison]::OrdinalIgnoreCase)) { Copy-Item -LiteralPath $file.FullName -Destination $destination -Force }
    }
    $devices += $bundle
    $profile = @{ schema = 1; devices = $devices; drive = $mountDrive; storage_origin = 'https://storage.example.invalid'; rc = @{ port = Get-KvmFreePort; username = 'kvm'; password = New-KvmSecret }; installed_utc = [DateTime]::UtcNow.ToString('o') }
    $rules = @()
    $userId = Get-KvmStableId ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
    foreach ($device in $devices) {
        $hostEntry = Get-KvmProperty $device 'host'
        if ($null -eq $hostEntry) { continue }
        $adapter = Get-KvmUsbAdapter $hostEntry
        if ($null -eq $adapter) { continue }
        $rules += @{ name = 'PortableKVM-' + $userId + '-' + (Get-KvmStableId ([string]$hostEntry.host_id)); program = Join-Path $appRoot 'bin\KvmHostBridge.exe'; local_address = [string]$hostEntry.usb_host_ipv4; remote_address = [string]$hostEntry.usb_kvm_ipv4; port = 28507; interface_alias = [string]$adapter.Name }
    }
    if ($WithMonitors -and !$rules.Count) { throw 'USB connection lost before setup.' }
    if (($hasDrive -and !(Test-KvmWinFsp)) -or $rules.Count -gt 0) {
        $systemRequestPath = Join-Path $appRoot 'runtime\system-install.json'
        $resultPath = Join-Path $appRoot 'runtime\system-result.json'
        if (Test-Path -LiteralPath $resultPath) { Remove-Item -LiteralPath $resultPath -Force }
        $winfspSpec = Get-KvmProperty $dependencies 'winfsp'
        $request = @{ action = 'install'; result_path = $resultPath; winfsp_path = $winfspPath; winfsp_sha256 = [string](Get-KvmProperty $winfspSpec 'sha256' ''); winfsp_signer_thumbprint = [string](Get-KvmProperty $winfspSpec 'publisher_thumbprint' ''); firewall_rules = $rules }
        Write-KvmJson $systemRequestPath $request
        $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $elevatedArguments = @('-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', $PSCommandPath, '-SystemPhase', '-RequestPath', $systemRequestPath)
        if ($WithMonitors) {
            $elevatedArguments += @('-WithMonitors', '-MonitorTokenFile', $MonitorTokenFile, '-InstallerSid', [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
        }
        $systemProcess = Start-Process -FilePath $powershell -ArgumentList (($elevatedArguments | ForEach-Object { ConvertTo-KvmProcessArgument $_ }) -join ' ') -Verb RunAs -WindowStyle Hidden -Wait -PassThru
        if (-not (Test-Path -LiteralPath $resultPath)) { throw 'Windows did not finish the driver/firewall setup.' }
        $systemResult = Read-KvmJson $resultPath
        if (-not $systemResult.ok) { throw ('Windows setup failed: ' + [string]$systemResult.error) }
        if ($systemResult.reboot_required) { Write-Warning 'WinFsp requests a Windows restart before the drive can be used.' }
    }
    Write-KvmProtectedJson $profilePath $profile
    $previousRules = @()
    if (Test-Path -LiteralPath (Join-Path $appRoot 'manifest.json')) { $previousRules = @(Get-KvmProperty (Read-KvmJson (Join-Path $appRoot 'manifest.json')) 'firewall_rules' @()) }
    $allRules = @(($previousRules + @($rules | ForEach-Object { $_.name })) | Select-Object -Unique)
    $manifest = @{ schema = 1; installed_utc = $profile.installed_utc; rclone_version = [string](Get-KvmProperty (Get-KvmProperty $dependencies 'rclone') 'version' ''); rclone_sha256 = if ($hasDrive) { (Get-FileHash -LiteralPath (Join-Path $appRoot 'bin\rclone.exe') -Algorithm SHA256).Hash.ToLowerInvariant() } else { '' }; firewall_rules = $allRules; storage_app = $storageAppStatus }
    Write-KvmJson (Join-Path $appRoot 'manifest.json') $manifest
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $startScript = Join-Path $appRoot 'scripts\Start-PortableKVM.ps1'
    $baseArgs = @('-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-WindowStyle', 'Hidden', '-File', $startScript)
    $menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Portable KVM'
    $null = [IO.Directory]::CreateDirectory($menu)
    if ($hasDrive) { New-KvmShortcut (Join-Path $menu 'KVM.lnk') $powershell ($baseArgs + '-OpenExplorer') (Join-Path $env:WINDIR 'System32\shell32.dll,9') }
    if ($hasDrive) { New-KvmShortcut (Join-Path $menu 'KVM Storage.lnk') $powershell ($baseArgs + '-OpenStorage') (Join-Path $env:WINDIR 'System32\shell32.dll,4') }
    if (-not $NoAutostart) {
        New-KvmShortcut (Join-Path ([Environment]::GetFolderPath('Startup')) 'Portable KVM.lnk') $powershell $baseArgs (Join-Path $env:WINDIR 'System32\shell32.dll,9')
    }
    $stopPath = Join-Path $appRoot 'runtime\stop.request'
    if (Test-Path -LiteralPath $stopPath) { Remove-Item -LiteralPath $stopPath -Force }
    if ($ConsumeBundle -and -not [string]::Equals($BundlePath, $profilePath, [StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $BundlePath -Force }
    if (-not $NoStart) { if ($hasDrive) { $baseArgs += '-OpenExplorer' }; $null = Start-KvmProcess $powershell $baseArgs }
    if (!$hasDrive) { Write-Output 'USB host installed without a network drive.'; return }
    Write-Output ('Installed for the current Windows user. Explorer drive: ' + $mountDrive + '. USB host sharing: ' + ($null -ne $hostConfig) + '.')
    Write-Output 'Connection credentials are protected with Windows DPAPI. Upload cache is preserved across restarts.'
} catch {
    # Restore the previous installation, including its DPAPI profile. Never delete upload data.
    foreach ($directory in @('bin', 'scripts')) {
        $saved = Join-Path $backup $directory
        if (Test-Path -LiteralPath $saved) {
            Copy-Item -Path (Join-Path $saved '*') -Destination (Join-Path $appRoot $directory) -Recurse -Force
        }
    }
    $savedProfile = Join-Path $backup 'profile.dpapi'
    if (Test-Path -LiteralPath $savedProfile) { Copy-Item -LiteralPath $savedProfile -Destination $profilePath -Force }
    $stopPath = Join-Path $appRoot 'runtime\stop.request'
    if (Test-Path -LiteralPath $stopPath) { Remove-Item -LiteralPath $stopPath -Force }
    if ($null -ne $oldProfile) {
        $oldStart = Join-Path $appRoot 'scripts\Start-PortableKVM.ps1'
        if (Test-Path -LiteralPath $oldStart) { $null = Start-KvmProcess (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') @('-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-WindowStyle', 'Hidden', '-File', $oldStart) }
    }
    throw
}
