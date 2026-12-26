# Installation runs per user. WinFsp and TPM activation prompt separately.
[CmdletBinding()]
param([switch]$Install,[string]$BuildOnly,[string]$Prebuilt,
      [string]$HostCertificate,[string]$OfflineDirectory,[string]$UsbWindows,[string]$UsbKvm)
$ErrorActionPreference='Stop'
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
$version=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'Release.txt')).Trim()
if ($version -cnotmatch '^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$' -or
    @($version.Split('.')|Where-Object { [int]$_ -ge 65535 }).Count) { throw 'Invalid TID release version.' }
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
$parts+='TidVersion.cs'
[IO.File]::WriteAllText("$sdk\TidVersion.cs",('[assembly:System.Reflection.AssemblyVersion("'+$version+'.0")][assembly:System.Reflection.AssemblyFileVersion("'+$version+'.0")]'))
$extra+="$sdk\TidVersion.cs"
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
    $parts+=@('server.der','usb.txt')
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
Write-Output 'RCLONE'
$archive=Get-KvmDependency @{url='https://downloads.rclone.org/v1.76.0/rclone-v1.76.0-windows-amd64.zip';sha256='8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'} 'rclone' $root 32193987
Write-Output 'UNPACK'
Install-KvmRclone $archive (Join-Path $root 'rclone.exe')
if (!(Test-KvmWinFsp)) {
    Write-Output 'WINFSP'
    $msi=Get-KvmDependency @{url='https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi';sha256='36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'} 'winfsp' $root 2220032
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
Write-Output 'SHORTCUT'
if ($Prebuilt) {
    $incoming=$target+'.'+[guid]::NewGuid().ToString('N')
    try {
        [IO.File]::Copy($Prebuilt,$incoming)
        if ([IO.File]::Exists($target)) { [IO.File]::Replace($incoming,$target,($target+'.previous')) }
        else { [IO.File]::Move($incoming,$target) }
    } finally { if ([IO.File]::Exists($incoming)) { [IO.File]::Delete($incoming) } }
}
$menu=Join-Path ([Environment]::GetFolderPath('Programs')) 'TID Drive.lnk'
New-KvmShortcut $menu $target @() ''
$shell=New-Object -ComObject WScript.Shell
$shortcut=$shell.CreateShortcut($menu)
$shortcut.WindowStyle=1
$shortcut.Save()
if (!$Prebuilt) { $null=Start-KvmProcess $target @() @{} -Visible }
