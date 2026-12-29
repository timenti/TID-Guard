# Installation runs per user. WinFsp and TPM activation prompt separately.
[CmdletBinding()]
param([switch]$Install,[string]$BuildOnly,[string]$Prebuilt,[string]$DriveMountFile,
      [string]$HostCertificate,[string]$OfflineDirectory,[string]$UsbWindows,[string]$UsbKvm,[string]$MonitorAgentFile)
$ErrorActionPreference='Stop'
if ($BuildOnly -and ($Prebuilt -or $Install)) {throw 'Build and installation cannot be combined.'}
if ($DriveMountFile -and (!$BuildOnly -or $HostCertificate -or !$OfflineDirectory)) {throw 'Use the Drive component only with -BuildOnly and -OfflineDirectory.'}
$driveDigest='3AF1509B538FFD3AC875616692A582CF239E234313A9F6B3651297AE5C494960'
$driverDigest='36CE01F9EEDBBE6842B7FB4BEDC79D7D4F71983E8ACEB6877B46A07B331C7E19'
function Assert-TidDriveDigest([string]$File,[string]$Digest) {
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Digest) {throw 'Drive component mismatch'}
}
function Publish-TidDriveFiles([string]$Directory,[Collections.IDictionary]$Sources,[scriptblock]$Finish) {
    # Stage every member locally before the first replacement. Preserve older backups.
    $staged=@()
    $committed=@()
    $suffix=[guid]::NewGuid().ToString('N')
    try {
        foreach ($leaf in $Sources.Keys) {
            if ($leaf -notin @('TIDDrive.exe','rclone.exe','rclone-NOTICE.txt')) {throw 'Unexpected Drive member'}
            $dest=Join-Path $Directory $leaf
            $src=$Sources[$leaf]
            $expected=(Get-FileHash -LiteralPath $src).Hash
            if ([IO.File]::Exists($dest) -and (Get-FileHash -LiteralPath $dest).Hash -eq $expected) {continue}
            $item=[pscustomobject]@{File=$dest; Incoming="$dest.$suffix.new"; Backup="$dest.$suffix.previous"; Existed=[IO.File]::Exists($dest)}
            [IO.File]::Copy($src,$item.Incoming)
            $staged+=$item
            Assert-TidDriveDigest $item.Incoming $expected
        }
        foreach ($item in $staged) {
            if ($item.Existed) {[IO.File]::Replace($item.Incoming,$item.File,$item.Backup)}
            else {[IO.File]::Move($item.Incoming,$item.File)}
            $committed+=$item
        }
        & $Finish
    } catch {
        $failure=$_
        $incomplete=$false
        for($i=$committed.Count-1;$i -ge 0;$i--){
            $item=$committed[$i]
            try{
                if ($item.Existed) {[IO.File]::Replace($item.Backup,$item.File,[System.Management.Automation.Language.NullString]::Value)}
                else {[IO.File]::Delete($item.File)}
            }catch{$incomplete=$true}
        }
        if($incomplete){Write-Output 'RESTORE_REQUIRED';throw 'Backup retained. Manual recovery required.'}
        throw $failure
    } finally {
        foreach($item in $staged){if([IO.File]::Exists($item.Incoming)){[IO.File]::Delete($item.Incoming)}}
    }
}
if ($HostCertificate -and (!$BuildOnly -or $Install -or $Prebuilt)) {throw 'Use -BuildOnly for TID Host.'}
. (Join-Path $PSScriptRoot 'Storage\Install-PortableKVM.ps1') -LibraryOnly
$root=Join-Path $env:LOCALAPPDATA 'TID Guard\Remote'
if ($BuildOnly) { $target=$BuildOnly }
else {
    Assert-KvmOrdinaryUser
    Protect-KvmDirectory $root
    $target=Join-Path $root 'TIDDrive.exe'
}
if (!$Prebuilt) {
$files=@('Remote-Drive.ps1','Storage\PortableKVM.Common.ps1','Storage\Install-PortableKVM.ps1')
$extra=@()
if ($HostCertificate) {
    $files=@('Host-Setup.ps1','Install-NanoKVM.ps1','Install-WindowsPortable.ps1','windows-monitor-agent.ps1',
        'MonitorInventory.ps1','NanoKVM-Projector.cs','NanoKVM-DisplayTopology.ps1','Choose-HDMI.ps1','Login-HDMI.ps1',
        'Storage\PortableKVM.Common.ps1','Storage\Install-PortableKVM.ps1','Storage\Start-PortableKVM.ps1',
        'Storage\PortableKVM.Mount.ps1','Storage\HostBridge.cs','Storage\Uninstall-PortableKVM.ps1')
    $extra=@('/define:TID_HOST','/reference:Microsoft.CSharp.dll','/reference:System.IO.Compression.dll','/reference:System.IO.Compression.FileSystem.dll',
        (Join-Path $PSScriptRoot 'TIDHost.cs'))
}
$resources=@($files | ForEach-Object { "/resource:$(Join-Path $PSScriptRoot $_),$(Split-Path $_ -Leaf)" })
$sdk=Join-Path ([IO.Path]::GetTempPath()) ('TidWebView-'+[guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($sdk)|Out-Null
$parts=@()
try {
if ($HostCertificate) {
    foreach($address in @($UsbWindows,$UsbKvm)) {
        if ($address -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -or
            [Net.IPAddress]::Parse($address).ToString() -cne $address) {throw 'Expected private USB IPv4 addresses.'}
    }
    if ($UsbWindows -eq $UsbKvm) {throw 'USB addresses must be different.'}
    $cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new([IO.File]::ReadAllBytes($HostCertificate))
    if ($cert.HasPrivateKey -or $cert.NotAfter -le [DateTime]::Now) {throw 'Expected a current public certificate.'}
    [IO.File]::WriteAllBytes("$sdk\server.der",$cert.RawData)
    [IO.File]::WriteAllLines("$sdk\usb.txt",@($UsbWindows,$UsbKvm))
    $resources+=@("/resource:$sdk\server.der,server.der","/resource:$sdk\usb.txt,usb.txt")
    $parts+=@('server.der','usb.txt','TIDMonitorHost.exe')
    if ($MonitorAgentFile) {
        # Release builds can embed the exact agent tested on the physical host.
        $binary=(Resolve-Path -LiteralPath $MonitorAgentFile).Path
        if ([Reflection.AssemblyName]::GetAssemblyName($binary).Name -cne 'TIDMonitorHost') {throw 'Expected TIDMonitorHost.exe'}
        [IO.File]::Copy($binary,"$sdk\TIDMonitorHost.exe")
    } else {
        $null=& (Join-Path $PSScriptRoot 'Build-TidMonitorAgent.ps1') -OutFile "$sdk\TIDMonitorHost.exe"
    }
    $resources+="/resource:$sdk\TIDMonitorHost.exe,TIDMonitorHost.exe"
    $pins=@{
        'rclone-v1.76.0-windows-amd64.zip'='8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'
        'winfsp-2.2.26323.msi'='36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'
    }
    foreach ($name in $pins.Keys) {
        $file=Join-Path $OfflineDirectory $name
        if ((Get-FileHash -LiteralPath $file).Hash -ne $pins[$name]) {throw "Offline package mismatch: $name"}
        $resources+="/resource:$file,$name"
    }
}
if ($DriveMountFile) {
    Assert-TidDriveDigest $DriveMountFile $driveDigest
    $driverFile=Join-Path $OfflineDirectory 'winfsp-2.2.26323.msi'
    Assert-TidDriveDigest $driverFile $driverDigest
    $upstream=Join-Path $OfflineDirectory 'rclone-v1.76.0-windows-amd64.zip'
    Assert-TidDriveDigest $upstream '8B4FD2737ADE4E70C057EF4A49DEB7CFFE94B0FB9D7587C189D149823F21A1DC'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $notice=Join-Path $sdk 'rclone-NOTICE.txt'
    $parts+='rclone-NOTICE.txt'
    $dist=[IO.Compression.ZipFile]::OpenRead($upstream)
    try{[IO.Compression.ZipFileExtensions]::ExtractToFile($dist.GetEntry('rclone-v1.76.0-windows-amd64/README.txt'),$notice)}
    finally{$dist.Dispose()}
    $resources+=@("/resource:$DriveMountFile,tid-mount.exe","/resource:$driverFile,winfsp-2.2.26323.msi","/resource:$notice,rclone-NOTICE.txt")
    $extra+='/define:TID_DRIVE_BUNDLE'
}
if ($OfflineDirectory -and (Test-Path -LiteralPath (Join-Path $OfflineDirectory 'WebView2Loader.dll'))) {
    $sdkFiles=@{
        'Microsoft.Web.WebView2.Core.dll'='E6C517412C245C0F0D65FC494D4F7BF883EBA3CFD7023C3F66CC1FE774EC0A22'
        'Microsoft.Web.WebView2.WinForms.dll'='362EDE7ADC427FF631CD313418D6D331C01EB1F7874A5CA54911130739792145'
        'WebView2Loader.dll'='2F965E10AED3B356A408978A0E6D74EB86E3E722DD008FA9AD39F68884479E85'
        'LICENSE.txt'='0AF8F1B807512AAE39C2AC1AA4D0CAE65CABECB6FD554B8439A5162A0D6ECA55'
        'NOTICE.txt'='106423785C5B7EBA0A8E61D1837F2132E9C828E20AD530F565D981C1DF60DD90'
    }
    foreach($name in $sdkFiles.Keys){
        $local=Join-Path $sdk $name
        $parts+=$name
        [IO.File]::Copy((Join-Path $OfflineDirectory $name),$local)
        Assert-TidDriveDigest $local $sdkFiles[$name]
        $resources+="/resource:$local,$name"
    }
} elseif ($DriveMountFile) {
    throw 'Offline WebView2 resources required.'
} else {
$zip=Join-Path $sdk 'sdk.zip'
$uri='https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3537.50/microsoft.web.webview2.1.0.3537.50.nupkg'
if ($env:TID_WEBVIEW_PACKAGE) {Copy-Item -LiteralPath $env:TID_WEBVIEW_PACKAGE -Destination $zip}
else {(New-Object Net.WebClient).DownloadFile($uri,$zip)}
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne '5EA526BBD728ADDA0DA4D31219267E96460494A427E4894C4E09D9F320F4B9AA') {throw 'WebView2 package mismatch'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$package=[IO.Compression.ZipFile]::OpenRead($zip)
$webParts=@('lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt')
$parts+=$webParts
try{
    foreach ($part in $webParts){
        $local=Join-Path $sdk (Split-Path $part -Leaf)
        [IO.Compression.ZipFileExtensions]::ExtractToFile($package.GetEntry($part),$local)
        $resources+="/resource:$local,$(Split-Path $part -Leaf)"
    }
} finally {$package.Dispose()}
}
$model=Join-Path $PSScriptRoot 'drive-model.js'
$resources+="/resource:$model,model.js"
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$meta=Join-Path $env:WINDIR 'System32\WinMetadata'
$lib=Join-Path $env:WINDIR 'Microsoft.NET\assembly\GAC_MSIL'
$refs=@("$meta\Windows.Security.winmd","$meta\Windows.Foundation.winmd")
foreach ($name in 'System.Runtime','System.Runtime.WindowsRuntime') {
    $refs+=(Get-ChildItem "$lib\$name\*\$name.dll" | Select-Object -First 1).FullName
}
$refs+=@("$sdk\Microsoft.Web.WebView2.Core.dll","$sdk\Microsoft.Web.WebView2.WinForms.dll")
$refs=@($refs|ForEach-Object { "/reference:$_" })
& $compiler @refs @resources "/win32icon:$PSScriptRoot\Drive.ico" "/resource:$PSScriptRoot\Housing.png,Housing.png" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /reference:System.Web.Extensions.dll /reference:System.Security.dll /reference:System.Net.Http.dll "/out:$target" @extra (Join-Path $PSScriptRoot 'TIDDrive.cs')
if ($LASTEXITCODE) {throw 'Не удалось собрать TID Drive. Закройте предыдущую версию.'}
} finally {
    foreach ($part in @($parts)+@('sdk.zip')){
        if ($part){[IO.File]::Delete((Join-Path $sdk (Split-Path $part -Leaf)))}
    }
    [IO.Directory]::Delete($sdk)
}
if ($BuildOnly) {return}
}
if ($Prebuilt -and !$Install) {throw 'Expected interactive install.'}
$localMount=Join-Path $PSScriptRoot 'tid-mount.exe'
$currentMount=Join-Path $root 'rclone.exe'
$payload=[ordered]@{}
$archive=$null
$bundled=$Prebuilt -and [IO.File]::Exists($localMount)
if ($bundled) {
    Write-Output 'COMPONENTS'
    Assert-TidDriveDigest $localMount $driveDigest
    $payload['rclone.exe']=$localMount
    $payload['rclone-NOTICE.txt']=Join-Path $PSScriptRoot 'rclone-NOTICE.txt'
} elseif ([IO.File]::Exists($currentMount) -and (Get-FileHash -LiteralPath $currentMount).Hash -eq $driveDigest) {
    Write-Output 'COMPONENTS'
} else {
    Write-Output 'RCLONE'
    $archive=Get-KvmDependency @{url='https://downloads.rclone.org/v1.76.0/rclone-v1.76.0-windows-amd64.zip';sha256='8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'} 'rclone' $root 32193987
}
if (!(Test-KvmWinFsp)) {
    if ($bundled) {
        $msi=Join-Path $PSScriptRoot 'winfsp-2.2.26323.msi'
        Assert-TidDriveDigest $msi $driverDigest
    } else {
    Write-Output 'WINFSP'
    $msi=Get-KvmDependency @{url='https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi';sha256='36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'} 'winfsp' $root 2220032
    }
    if ((Get-AuthenticodeSignature -LiteralPath $msi).Status -ne 'Valid') {throw 'Подпись WinFsp не подтверждена.'}
    # A prebuilt client obtains explicit consent in its own window, then Windows shows UAC.
    $installer=Join-Path $env:WINDIR 'System32\msiexec.exe'
    if ($Prebuilt) {
        [Console]::WriteLine('DRIVER')
        if ([Console]::ReadLine() -ne 'install') {throw 'Cancelled'}
        if ((Get-FileHash -LiteralPath $msi).Hash -ne '36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19') {throw 'WinFsp changed'}
        $options=New-Object Diagnostics.ProcessStartInfo
        $options.FileName=$installer
        $options.Verb='runas'
        $options.UseShellExecute=$true
        $options.Arguments='/i "'+$msi+'" /qn /norestart'
        $driver=[Diagnostics.Process]::Start($options)
        $driver.WaitForExit()
        if ($driver.ExitCode -eq 3010) { [Console]::WriteLine('REBOOT'); throw 'Restart required' }
        if ($driver.ExitCode) {throw 'WinFsp installation failed'}
    } else { & $installer /i $msi /norestart | Out-Null }
    if (!(Test-KvmWinFsp)) {throw 'Завершите установку WinFsp и повторите запуск.'}
}
if ($Prebuilt) {$payload['TIDDrive.exe']=$Prebuilt}
$working=$null
try {
if ($archive) {
    Write-Output 'UNPACK'
    $working=Join-Path $root ('mount-'+[guid]::NewGuid().ToString('N')+'.tmp')
    Install-KvmRclone $archive $working
    $payload['rclone.exe']=$working
}
Write-Output 'SHORTCUT'
Publish-TidDriveFiles $root $payload {
$menu=Join-Path ([Environment]::GetFolderPath('Programs')) 'TID Drive.lnk'
New-KvmShortcut $menu $target @() ''
$shell=New-Object -ComObject WScript.Shell
$shortcut=$shell.CreateShortcut($menu)
$shortcut.WindowStyle=1
$shortcut.Save()
}
}finally{if($working -and [IO.File]::Exists($working)){[IO.File]::Delete($working)}}
if (!$Prebuilt) { $null=Start-KvmProcess $target @() @{} -Visible }
