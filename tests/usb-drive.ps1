$ErrorActionPreference = 'Stop'
function Assert-Root($state, $folder, $worker, $expected) {
    $result = Get-KvmRootStatus $state $folder $worker
    if ($result -ne 'checking') { throw "Expected pending check, got $result" }
    if (!$state.pending.AsyncWaitHandle.WaitOne(5000)) { throw 'Directory check stalled' }
    $result = Get-KvmRootStatus $state $folder $worker
    if ($result -ne $expected) { throw "Expected $expected, got $result" }
}
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('tid-usb-' + [guid]::NewGuid().ToString('N'))
$null = [IO.Directory]::CreateDirectory($testRoot)
try {
    & {
        $source='windows/Storage'
        $dir = Join-Path (Split-Path $PSScriptRoot) $source
        foreach ($script in @('Install-PortableKVM.ps1','Start-PortableKVM.ps1')) {
            $errors = $null
            $null = [Management.Automation.Language.Parser]::ParseFile((Join-Path $dir $script),[ref]$null,[ref]$errors)
            if ($errors) { throw $errors[0] }
        }
        . (Join-Path $dir 'PortableKVM.Common.ps1')
        . (Join-Path $dir 'PortableKVM.Mount.ps1')
        if (!('PortableKvmUsb' -as [type])) {
            $code=[IO.File]::ReadAllText((Join-Path $dir 'PortableKVM.Common.ps1'))
            $cs=[regex]::Match($code,"(?s)-TypeDefinition @'(.*?)'@").Groups[1].Value
            $refs=@('System.Windows.Forms','System.Drawing','System')
            if ($PSVersionTable.PSEdition -eq 'Core') {
                # Exercise the .NET Framework client in PowerShell Core too.
                $cs="#pragma warning disable SYSLIB0014`n"+$cs
                $refs=@(Get-ChildItem "$PSHOME/ref/*.dll" | ForEach-Object { $_.FullName })
                $refs+=@('System.Windows.Forms','System.Windows.Forms.Primitives','System.Drawing.Common','Microsoft.Win32.SystemEvents')
                $refs+=@(Get-ChildItem "$PSHOME/System.Private.Windows*.dll" | ForEach-Object { $_.FullName })
            }
            Add-Type -ReferencedAssemblies $refs -TypeDefinition $cs
            $bmp = [Drawing.Bitmap]::new(896,640)
            $canvas = [Drawing.Graphics]::FromImage($bmp)
            try {
                $canvas.ScaleTransform(2,2)
                foreach ($phase in @(1.0,0.68,0.01,0.0)) {
                    [TidUsbPrompt]::Render($canvas,'TEST-PC','123456',$phase,($phase -eq 0),$false)
                    if ($env:TID_USB_PREVIEW -and $phase -in @(0.68,0.0)) {
                        $bmp.Save((Join-Path $env:TID_USB_PREVIEW ("usb-$phase.png")),[Drawing.Imaging.ImageFormat]::Png)
                    }
                }
            } finally { $canvas.Dispose(); $bmp.Dispose() }
        }
        $profile=@{devices=@(@{schema=1; device_id='test'; label='Portable KVM'
            host=@{usb_host_ipv4='192.168.9.2';usb_kvm_ipv4='192.168.9.1';host_id='fixture';port=28507
                   username='dummy';password='dummy';tls_pfx_base64='dummy';tls_pfx_password='dummy'}
            s3=@{usb_id=('a'*32);endpoint='https://192.168.9.1:28503';bucket='kvm';access_key_id='dummy';secret_access_key='dummy'}})}
        $plan = Get-KvmMountPlan $profile
        if ($plan.mode -ne 'usb' -or $plan.remote -notlike '*:kvm/Portable KVM/KVM/') { throw 'Wrong root' }
        & {
            # A disk-only setup has a USB adapter and no reverse bridge.
            $device=$profile.devices[0]
            $device.usb_drive=@{link=@{usb_host_ipv4='192.168.9.2';usb_kvm_ipv4='192.168.9.1'}}
            $device.Remove('host')
            $copy=ConvertFrom-Json (ConvertTo-Json -InputObject $profile -Depth 10)
            if ((Get-KvmMountPlan $copy).mode -ne 'usb' -or (Get-KvmProperty $copy.devices[0] 'host')) {
                throw 'Disk-only setup unexpectedly requires a host bridge'
            }
        }
        $profile.devices[0].s3.endpoint='https://example.invalid'
        try { $null=Get-KvmMountPlan $profile; throw 'Wrong endpoint accepted' }
        catch { if ($_.Exception.Message -ne 'Incorrect USB drive profile.') { throw } }
        $state = @{}
        Assert-Root $state $testRoot 1 'mounted'
        $child = Join-Path $testRoot 'sample'
        Assert-Root $state $child 1 'unavailable'
        $null = [IO.Directory]::CreateDirectory($child)
        Assert-Root $state $child 2 'mounted'
        Assert-Root $state $testRoot 2 'mounted'
        [IO.Directory]::Delete($child)
        $state = @{ worker=3; path=$testRoot; reader=$true; pending=@{IsCompleted=$false};
                    status='mounted'; clock=@{ElapsedMilliseconds=12001} }
        if ((Get-KvmRootStatus $state $testRoot 3) -ne 'timeout') { throw 'Stale drive remained ready' }
        if ((Get-KvmRootStatus $state $testRoot 4) -ne 'checking') { throw 'Reused previous result' }
        if ($state.reader -ne $true) { throw 'Duplicate probe' }
        $state = @{}
        $null = Get-KvmRootStatus $state $testRoot 5
        $null = $state.pending.AsyncWaitHandle.WaitOne(5000)
        Assert-Root $state $child 6 'unavailable'
        . (Join-Path $dir 'Install-PortableKVM.ps1') -LibraryOnly
        $packages = Join-Path $testRoot 'packages'
        $null = [IO.Directory]::CreateDirectory($packages)
        $spec = @{url='https://downloads.rclone.org/v1.76.0/rclone-v1.76.0-windows-amd64.zip'
                  sha256='8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'}
        $fixture = Join-Path $packages 'rclone-8b4fd2737ade4e70.zip'
        [IO.File]::WriteAllText($fixture,'broken')
        try {
            $null = Get-KvmDependency $spec 'rclone' $testRoot -OfflineDirectory $packages
            throw 'Invalid package accepted'
        } catch { if ($_.Exception.Message -notlike '*SHA-256 mismatch*') { throw } }
        [IO.File]::Delete($fixture)
        $spec.sha256 = '36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'
        $spec.url = 'https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi'
        $sample = Join-Path $packages 'sample'
        [IO.File]::WriteAllText($sample,'fixture')
        $spec.sha256 = (Get-FileHash -LiteralPath $sample).Hash.ToLowerInvariant()
        $fixture = Join-Path $packages ('winfsp-' + $spec.sha256.Substring(0,16) + '.msi')
        [IO.File]::Move($sample,$fixture)
        $copied = Get-KvmDependency $spec 'winfsp' $testRoot -OfflineDirectory $packages
        if ((Get-FileHash -LiteralPath $copied).Hash -ne $spec.sha256) { throw 'Incorrect package' }
        [IO.File]::Delete($copied)
        [IO.File]::Delete($fixture)
        [IO.Directory]::Delete($packages)
        Write-Output "USB drive checks passed ($source)"
    }
} finally {
    if ([IO.Directory]::Exists((Join-Path $testRoot 'sample'))) { [IO.Directory]::Delete((Join-Path $testRoot 'sample')) }
    [IO.Directory]::Delete($testRoot)
}
