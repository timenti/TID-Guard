# Portable KVM Windows connector. Windows PowerShell 5.1 / .NET Framework 4.8.
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

function Get-KvmProperty($Object, [string]$Name, $Default = $null) {
    if ($null -ne $Object) {
        if ($Object -is [Collections.IDictionary]) {
            if ($Object.Contains($Name)) { return $Object[$Name] }
            return $Default
        }
        $property = $Object.PSObject.Properties[$Name]
        if ($null -ne $property) { return $property.Value }
    }
    return $Default
}

function Get-KvmRoot {
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is unavailable. Run as the signed-in Windows user.' }
    return (Join-Path $env:LOCALAPPDATA 'PortableKVM')
}

function Test-KvmAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-KvmOrdinaryUser {
    if (Test-KvmAdministrator) {
        throw 'Run this connector as your normal Windows user. It requests elevation separately for the driver and USB firewall rule.'
    }
}

function Assert-KvmNoReparsePath([string]$Path) {
    $current = [IO.Path]::GetFullPath($Path)
    while ($current) {
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw ('Reparse-point paths are not permitted here: ' + $current)
            }
        }
        $parent = [IO.Directory]::GetParent($current)
        if ($null -eq $parent) { break }
        $current = $parent.FullName
    }
}

function Protect-KvmDirectory([string]$Path) {
    Assert-KvmNoReparsePath $Path
    if (-not (Test-Path -LiteralPath $Path)) { $null = [IO.Directory]::CreateDirectory($Path) }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($sid)
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $propagate = [Security.AccessControl.PropagationFlags]::None
    $allow = [Security.AccessControl.AccessControlType]::Allow
    foreach ($principal in @($sid, $systemSid)) {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($principal, 'FullControl', $inherit, $propagate, $allow)
        $null = $acl.AddAccessRule($rule)
    }
    [IO.Directory]::SetAccessControl($Path, $acl)
}

function Initialize-KvmDirectories([string]$Root) {
    Protect-KvmDirectory $Root
    foreach ($name in @('bin', 'scripts', 'runtime', 'logs', 'cache', 'packages', 'previous')) {
        Protect-KvmDirectory (Join-Path $Root $name)
    }
}

function Write-KvmBytesAtomic([string]$Path, [byte[]]$Bytes) {
    Assert-KvmNoReparsePath $Path
    $temporary = $Path + '.tmp-' + [Guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllBytes($temporary, $Bytes)
        # Windows PowerShell 5.1 coerces $null to an empty string for this .NET
        # string parameter. Pass an actual null backup path to File.Replace.
        if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($temporary, $Path, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temporary, $Path) }
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
    }
}

function Write-KvmJson([string]$Path, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 30 -Compress
    Write-KvmBytesAtomic $Path ([Text.Encoding]::UTF8.GetBytes($json))
}

function Read-KvmJson([string]$Path) {
    return (ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)))
}

function Write-KvmProtectedJson([string]$Path, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 30 -Compress
    $clear = [Text.Encoding]::UTF8.GetBytes($json)
    try {
        $protected = [Security.Cryptography.ProtectedData]::Protect($clear, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
        Write-KvmBytesAtomic $Path $protected
    } finally { [Array]::Clear($clear, 0, $clear.Length) }
}

function Read-KvmProtectedJson([string]$Path) {
    $clear = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($Path), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    try { return (ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($clear))) }
    finally { [Array]::Clear($clear, 0, $clear.Length) }
}

function New-KvmSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes); return [Convert]::ToBase64String($bytes) }
    finally { $rng.Dispose() }
}

function Get-KvmStableId([string]$Value) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value))).Replace('-', '').Substring(0, 20).ToLowerInvariant()) }
    finally { $sha.Dispose() }
}

function Assert-KvmHttpsUrl([string]$Value) {
    $uri = $null
    if (-not [Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri) -or $uri.Scheme -ne 'https' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment) {
        throw 'An HTTPS URL without embedded credentials, query, or fragment is required.'
    }
    return $uri
}

function Assert-KvmBundle($Bundle) {
    if ([int](Get-KvmProperty $Bundle 'schema' 0) -ne 1) { throw 'Unsupported pairing bundle schema.' }
    if ([string](Get-KvmProperty $Bundle 'device_id' '') -notmatch '^[A-Za-z0-9._-]{1,128}$') { throw 'Invalid device identifier.' }
    $label = [string](Get-KvmProperty $Bundle 'label' '')
    if (-not $label -or $label.Length -gt 100 -or $label -match '[\\/:*?"<>|=\x00-\x1f]' -or $label -match '[. ]$') { throw 'Invalid Windows device label.' }
    $s3 = Get-KvmProperty $Bundle 's3'
    if ($null -eq $s3) {
        if (!(Get-KvmProperty $Bundle 'host')) { throw 'A USB host or an Explorer connection is required.' }
    } else {
        $null = Assert-KvmHttpsUrl ([string](Get-KvmProperty $s3 'endpoint' ''))
        if ([string](Get-KvmProperty $s3 'bucket' '') -ne 'kvm') { throw 'The Windows connector requires the kvm namespace bucket.' }
        foreach ($name in @('access_key_id', 'secret_access_key')) {
            $value = [string](Get-KvmProperty $s3 $name '')
            if (-not $value -or $value -match '[\x00-\x1f]') { throw ('Missing or invalid S3 ' + $name + '.') }
        }
        $prefix = [string](Get-KvmProperty $s3 'prefix' $label)
        if (-not $prefix -or $prefix -match '["\r\n]' -or $prefix.StartsWith('/') -or ($prefix.Split('/') -contains '..')) { throw 'Invalid device namespace prefix.' }
    }
    $hostConfig = Get-KvmProperty $Bundle 'host'
    if ($null -ne $hostConfig) {
        if ([string](Get-KvmProperty $hostConfig 'host_id' '') -notmatch '^[A-Za-z0-9._-]{1,128}$') { throw 'Invalid host identifier.' }
        foreach ($name in @('usb_host_ipv4', 'usb_kvm_ipv4')) {
            $address = $null
            if (-not [Net.IPAddress]::TryParse([string](Get-KvmProperty $hostConfig $name ''), [ref]$address) -or $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or [Net.IPAddress]::IsLoopback($address) -or $address.ToString() -eq '0.0.0.0') { throw ('Invalid ' + $name + '.') }
        }
        if ([int](Get-KvmProperty $hostConfig 'port' 28507) -ne 28507) { throw 'Unexpected USB bridge port.' }
        foreach ($name in @('username', 'password', 'tls_pfx_base64', 'tls_pfx_password')) {
            if (-not [string](Get-KvmProperty $hostConfig $name '')) { throw ('Missing host ' + $name + '.') }
        }
    }
}

function ConvertTo-KvmProcessArgument([string]$Value) {
    # Win32 CommandLineToArgvW quoting; no shell expansion, even for spaces or quotes.
    if ($Value -and $Value -notmatch '[\s"]') { return $Value }
    $builder = New-Object Text.StringBuilder
    $null = $builder.Append([char]34)
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq [char]92) { $slashes++; continue }
        if ($character -eq [char]34) {
            $null = $builder.Append([char]92, (2 * $slashes + 1))
            $null = $builder.Append([char]34)
        } else {
            if ($slashes -gt 0) { $null = $builder.Append([char]92, $slashes) }
            $null = $builder.Append($character)
        }
        $slashes = 0
    }
    if ($slashes -gt 0) { $null = $builder.Append([char]92, (2 * $slashes)) }
    $null = $builder.Append([char]34)
    return $builder.ToString()
}

function Start-KvmProcess([string]$Executable, [string[]]$Arguments, [hashtable]$Environment = @{}, [switch]$Visible) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $Executable
    $info.Arguments = (($Arguments | ForEach-Object { ConvertTo-KvmProcessArgument $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = -not $Visible
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Executable)
    if ([IO.Path]::GetFileName($Executable) -ieq 'rclone.exe') {
        foreach ($key in @($info.EnvironmentVariables.Keys)) {
            if ([string]$key -like 'RCLONE_*' -or [string]$key -like 'AWS_*') { $info.EnvironmentVariables.Remove([string]$key) }
        }
    }
    foreach ($key in $Environment.Keys) { $info.EnvironmentVariables[$key] = [string]$Environment[$key] }
    $process = [Diagnostics.Process]::Start($info)
    if ($null -eq $process) { throw ('Unable to start ' + [IO.Path]::GetFileName($Executable)) }
    return $process
}

function Get-KvmProcessRecord($Process) {
    return @{ pid = $Process.Id; started_utc = $Process.StartTime.ToUniversalTime().ToString('o'); executable = $Process.MainModule.FileName }
}

function Get-KvmOwnedProcess($Record) {
    if ($null -eq $Record) { return $null }
    try {
        $process = Get-Process -Id ([int]$Record.pid) -ErrorAction Stop
        if ($process.StartTime.ToUniversalTime().ToString('o') -ne [string]$Record.started_utc) { return $null }
        if (-not [string]::Equals($process.MainModule.FileName, [string]$Record.executable, [StringComparison]::OrdinalIgnoreCase)) { return $null }
        return $process
    } catch { return $null }
}

function Get-KvmFreePort {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    try { $listener.Start(); return $listener.LocalEndpoint.Port }
    finally { $listener.Stop() }
}

function Get-KvmDriveLetter([string]$Preferred = 'K:') {
    $used = @([IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 2).ToUpperInvariant() })
    $choices = @($Preferred) + @('K:', 'Z:', 'Y:', 'X:', 'W:', 'V:', 'U:', 'T:', 'S:', 'R:', 'Q:', 'P:', 'O:', 'N:', 'M:', 'L:')
    foreach ($choice in $choices | Select-Object -Unique) {
        if ($choice -match '^[K-Z]:$' -and $choice -notin $used) { return $choice }
    }
    throw 'No free drive letter is available for KVM.'
}

function Invoke-KvmRc($Profile, [string]$Method, $Body = @{}) {
    if ($Method -notmatch '^[a-z/-]+$') { throw 'Invalid local control method.' }
    $request = [Net.HttpWebRequest]::Create('http://127.0.0.1:' + [int]$Profile.rc.port + '/' + $Method)
    $request.Proxy = $null
    $request.Method = 'POST'
    $request.Timeout = 4000
    $request.ReadWriteTimeout = 4000
    $request.ContentType = 'application/json'
    $auth = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$Profile.rc.username + ':' + [string]$Profile.rc.password))
    $request.Headers['Authorization'] = 'Basic ' + $auth
    $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Body -Compress))
    $request.ContentLength = $bytes.Length
    $stream = $request.GetRequestStream()
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
    $response = $request.GetResponse()
    try {
        $reader = New-Object IO.StreamReader($response.GetResponseStream())
        try { return (ConvertFrom-Json -InputObject $reader.ReadToEnd()) } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Test-KvmMountIdle($Profile, $Record) {
    if ($null -eq (Get-KvmOwnedProcess $Record)) { return $true }
    try {
        $identity = Invoke-KvmRc $Profile 'core/pid'
        if ([int]$identity.pid -ne [int]$Record.pid) { return $false }
        $stats = Invoke-KvmRc $Profile 'vfs/stats'
        $cache = Get-KvmProperty $stats 'diskCache'
        if ($null -eq $cache) { return $false }
        return ([int]$cache.uploadsInProgress -eq 0 -and [int]$cache.uploadsQueued -eq 0 -and [int]$cache.erroredFiles -eq 0)
    } catch { return $false }
}

function Stop-KvmMountIfIdle($Profile, $Record) {
    $process = Get-KvmOwnedProcess $Record
    if ($null -eq $process) { return $true }
    if (-not (Test-KvmMountIdle $Profile $Record)) { return $false }
    try { $null = Invoke-KvmRc $Profile 'core/quit' @{ exitCode = 0 } } catch { }
    return $process.WaitForExit(6000)
}

function Stop-KvmHostBridgeIfIdle([string]$Root, $Device, $Process) {
    try {
    if ($null -eq $Process -or $Process.HasExited) { return $true }
    $hostConfig = Get-KvmProperty $Device 'host'
    if ($null -eq $hostConfig) { return $false }
    $expectedExe = Join-Path $Root 'bin\KvmHostBridge.exe'
    if (-not [string]::Equals($Process.MainModule.FileName, $expectedExe, [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $stateDir = Join-Path $Root ('runtime\host-' + (Get-KvmStableId ([string]$hostConfig.host_id)))
    if (-not [string]::Equals([IO.Path]::GetFullPath([string]$hostConfig.state_directory), [IO.Path]::GetFullPath($stateDir), [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $lifecyclePath = Join-Path $stateDir 'bridge-lifecycle.json'
    Assert-KvmNoReparsePath $lifecyclePath
    if (-not (Test-Path -LiteralPath $lifecyclePath) -or (Get-Item -LiteralPath $lifecyclePath).Length -gt 4096) { return $false }
    $lifecycle = Read-KvmJson $lifecyclePath
    if ([int](Get-KvmProperty $lifecycle 'schema' 0) -ne 1 -or [int](Get-KvmProperty $lifecycle 'pid' 0) -ne $Process.Id -or [string](Get-KvmProperty $lifecycle 'started_utc' '') -ne $Process.StartTime.ToUniversalTime().ToString('o') -or [string](Get-KvmProperty $lifecycle 'instance' '') -notmatch '^[a-f0-9]{32}$') { return $false }
    Write-KvmJson (Join-Path $stateDir 'bridge-stop.request') @{ pid = $Process.Id; started_utc = [string]$lifecycle.started_utc; instance = [string]$lifecycle.instance }
    # The bridge stops accepting requests, then drains request and publication
    # workers before disposing its Schannel certificate. Never force it down.
    return $Process.WaitForExit(1000)
    } catch {
        try { if ($null -ne $Process -and $Process.HasExited) { return $true } } catch { }
        return $false
    }
}

function Get-KvmUsbAdapter($HostConfig) {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress ([string]$HostConfig.usb_host_ipv4) -ErrorAction SilentlyContinue)
    foreach ($address in $addresses) {
        $adapter = Get-NetAdapter -InterfaceIndex $address.InterfaceIndex -ErrorAction SilentlyContinue
        if ($null -eq $adapter -or $adapter.Status -ne 'Up') { continue }
        $expected = [string](Get-KvmProperty $HostConfig 'usb_interface_guid' '')
        if ($expected) {
            if ([string]$adapter.InterfaceGuid -eq $expected) { return $adapter }
            continue
        }
        $cim = Get-CimInstance Win32_NetworkAdapter -Filter ('InterfaceIndex=' + $address.InterfaceIndex) -ErrorAction SilentlyContinue
        if ($null -ne $cim -and [string]$cim.PNPDeviceID -like 'USB\*') { return $adapter }
        if ([string]$adapter.InterfaceDescription -match '(?i)NCM|RNDIS|Remote NDIS|NanoKVM|USB.*Ethernet') { return $adapter }
    }
    return $null
}

function Get-KvmApprovedRoots([string]$MountDrive) {
    $roots = @()
    foreach ($disk in @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2 OR DriveType=3')) {
        if ([string]$disk.DeviceID -eq $MountDrive -or -not $disk.VolumeSerialNumber -or $null -eq $disk.Size) { continue }
        $rootPath = [string]$disk.DeviceID + '\'
        try { Assert-KvmNoReparsePath $rootPath } catch { continue }
        # Do not re-export NanoKVM's USB mass-storage image back into itself.
        if ([string]$disk.VolumeName -match '(?i)NanoKVM|Portable.?KVM|Timenti.?KVM') { continue }
        $letter = ([string]$disk.DeviceID).TrimEnd(':')
        $roots += @{ id = 'v2' + [Guid]::NewGuid().ToString('N').Substring(0,24); label = $letter; display_label = [string]$disk.DeviceID; path = $rootPath; volumeSerial = [string]$disk.VolumeSerialNumber; writable = $true }
    }
    return $roots
}

function Write-KvmStatus([string]$Root, $Value) {
    $Value.updated_utc = [DateTime]::UtcNow.ToString('o')
    Write-KvmJson (Join-Path $Root 'runtime\status.json') $Value
}
