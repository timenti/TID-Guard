. (Join-Path $PSScriptRoot 'PortableKVM.Common.ps1')

function Get-KvmMountEnvironment($Profile) {
    $environment = @{
        RCLONE_CONFIG_KVM_TYPE = 'combine'
        RCLONE_RC_USER = [string]$Profile.rc.username
        RCLONE_RC_PASS = [string]$Profile.rc.password
    }
    $upstreams = @()
    $labels = @{}
    foreach ($device in @($Profile.devices)) {
        Assert-KvmBundle $device
        if (!(Get-KvmProperty $device 's3')) { continue }
        if ($labels.ContainsKey(([string]$device.label).ToLowerInvariant())) { throw 'Device labels must be unique in the KVM folder.' }
        $labels[([string]$device.label).ToLowerInvariant()] = $true
        $remoteName = 'device_' + (Get-KvmStableId ([string]$device.device_id))
        $prefix = 'RCLONE_CONFIG_' + $remoteName.ToUpperInvariant() + '_'
        $s3 = $device.s3
        $environment[$prefix + 'TYPE'] = 's3'
        $environment[$prefix + 'PROVIDER'] = 'Other'
        $environment[$prefix + 'ENV_AUTH'] = 'false'
        $environment[$prefix + 'ACCESS_KEY_ID'] = [string]$s3.access_key_id
        $environment[$prefix + 'SECRET_ACCESS_KEY'] = [string]$s3.secret_access_key
        $environment[$prefix + 'ENDPOINT'] = ([string]$s3.endpoint).TrimEnd('/')
        $environment[$prefix + 'REGION'] = [string](Get-KvmProperty $s3 'region' 'us-east-1')
        $environment[$prefix + 'FORCE_PATH_STYLE'] = 'true'
        $environment[$prefix + 'NO_CHECK_BUCKET'] = 'true'
        $environment[$prefix + 'DIRECTORY_MARKERS'] = 'true'
        $namespace = ([string](Get-KvmProperty $s3 'prefix' $device.label)).TrimEnd('/')
        $upstream = [string]$device.label + '=' + $remoteName + ':kvm/' + $namespace
        $upstreams += ([string][char]34 + $upstream + [char]34)
    }
    $environment['RCLONE_CONFIG_KVM_UPSTREAMS'] = $upstreams -join ' '
    return $environment
}

function Get-KvmMountPlan($Profile) {
    $devices = @($Profile.devices | Where-Object { Get-KvmProperty $_ 's3' })
    if ($devices.Count -eq 1) {
        $device = $devices[0]
        Assert-KvmBundle $device
        $namespace = ([string](Get-KvmProperty $device.s3 'prefix' $device.label)).TrimEnd('/')
        if (Get-KvmProperty $device.s3 'usb_id') {
            if ($device.s3.endpoint -cne (Get-KvmUsbEndpoint $device) -or $device.s3.usb_id -cnotmatch '^[a-f0-9]{32}$') { throw 'Incorrect USB drive profile.' }
            # A trailing slash selects the directory directly. rclone otherwise
            # probes a same-named object first and may reject the mount as a file.
            return @{remote=('device_' + (Get-KvmStableId ([string]$device.device_id)) + ':kvm/Portable KVM/KVM/'); read_only=$false; mode='usb'}
        }
        if ([string]$device.label -ceq 'Portable KVM' -and $namespace -ceq 'Portable KVM') {
            # rclone 1.76 combine.Object.Update does not rebase its source
            # path before S3 multipart updates. Direct mounting preserves
            # exactly the same one-device Explorer tree and upload paths.
            return @{ remote = ('device_' + (Get-KvmStableId ([string]$device.device_id)) + ':kvm'); read_only = $false; mode = 'direct' }
        }
    }
    # Keep every device visible without enabling the upstream's unsafe path
    # translation for multipart replacement. No files or profiles are moved.
    return @{ remote = 'kvm:'; read_only = $true; mode = 'combined-read-only' }
}

function Start-KvmMount([string]$Root, $Profile) {
    $executable = Join-Path $Root 'bin\rclone.exe'
    if (-not (Test-Path -LiteralPath $executable)) { throw 'rclone.exe is missing. Run the connector installer again.' }
    $plan = Get-KvmMountPlan $Profile
    $arguments = @(
        'mount', [string]$plan.remote, [string]$Profile.drive,
        '--config', 'NUL', '--network-mode', '--volname', '\\PortableKVM\KVM',
        '--vfs-cache-mode', 'full', '--cache-dir', (Join-Path $Root 'cache'),
        '--vfs-cache-max-size', '20Gi', '--vfs-cache-min-free-space', '2Gi',
        '--vfs-cache-max-age', '72h', '--vfs-write-back', '2s',
        '--dir-cache-time', '3s', '--attr-timeout', '1s', '--poll-interval', '0',
        '--buffer-size', '1Mi', '--vfs-read-chunk-size', '8Mi', '--vfs-read-chunk-size-limit', '64Mi',
        '--s3-upload-cutoff', '64Mi', '--s3-chunk-size', '8Mi', '--s3-upload-concurrency', '1',
        '--s3-directory-markers', '--s3-no-check-bucket', '--s3-force-path-style',
        '--s3-sign-accept-encoding=false',
        '--header-upload', 'X-Amz-Meta-Nanokvm-Write-Policy: versioned-v1',
        '--transfers', '2', '--checkers', '4', '--retries', '6', '--low-level-retries', '10',
        '--timeout', '120s', '--contimeout', '15s',
        '--log-file', (Join-Path $Root 'logs\mount.log'), '--log-level', 'INFO',
        '--rc', '--rc-addr', ('127.0.0.1:' + [int]$Profile.rc.port), '--no-console'
    )
    if ($plan.read_only) { $arguments += '--read-only' }
    $envMap = Get-KvmMountEnvironment $Profile
    if ($plan.mode -eq 'usb') {
        $dev = @($Profile.devices | Where-Object { Get-KvmProperty $_ 's3' })[0]
        $link = Get-KvmUsbLink $dev
        if (!(Get-KvmUsbAdapter $link)) { throw 'USB disconnected.' }
        $pem = Join-Path $Root 'runtime\usb-server.pem'
        $der = [Convert]::FromBase64String($dev.usb_drive.certificate)
        $content = [Convert]::ToBase64String($der,[Base64FormattingOptions]::InsertLineBreaks)
        [IO.File]::WriteAllLines($pem,[string[]]@('-----BEGIN CERTIFICATE-----',$content,'-----END CERTIFICATE-----'),[Text.Encoding]::ASCII)
        $envMap['NO_PROXY'] = '*'
        $envMap['HTTPS_PROXY'] = ''
        $envMap['HTTP_PROXY'] = ''
        $arguments[[array]::IndexOf($arguments,'--cache-dir')+1] = Join-Path $Root ('cache\usb-' + $dev.s3.usb_id)
        $arguments += @('--ca-cert',$pem,'--bind',[string]$link.usb_host_ipv4)
    }
    return (Start-KvmProcess $executable $arguments $envMap)
}

function Start-KvmHostBridge([string]$Root, $Device) {
    $hostConfig = Get-KvmProperty $Device 'host'
    if ($null -eq $hostConfig) { return $null }
    $adapter = Get-KvmUsbAdapter $hostConfig
    if ($null -eq $adapter) { return $null }
    $executable = Join-Path $Root 'bin\KvmHostBridge.exe'
    if (-not (Test-Path -LiteralPath $executable)) { throw 'The USB host bridge is not installed.' }
    $configPath = Join-Path $Root ('runtime\host-' + (Get-KvmStableId ([string]$hostConfig.host_id)) + '.dpapi')
    Write-KvmProtectedJson $configPath $hostConfig
    return (Start-KvmProcess $executable @('--protected-config', $configPath))
}
