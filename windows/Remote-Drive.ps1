# Interactive setup. Only the normal Windows installer can request elevation.
[CmdletBinding()]
param([switch]$Install,[string]$BuildOnly,[string]$Prebuilt)
$ErrorActionPreference='Stop'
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
$resources=@($files | ForEach-Object { "/resource:$(Join-Path $PSScriptRoot $_),$(Split-Path $_ -Leaf)" })
$sdk=Join-Path ([IO.Path]::GetTempPath()) ('TidWebView-'+[guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($sdk)|Out-Null
try {
$zip=Join-Path $sdk 'sdk.zip'
$uri='https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3537.50/microsoft.web.webview2.1.0.3537.50.nupkg'
if ($env:TID_WEBVIEW_PACKAGE) {Copy-Item -LiteralPath $env:TID_WEBVIEW_PACKAGE -Destination $zip}
else {(New-Object Net.WebClient).DownloadFile($uri,$zip)}
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne '5EA526BBD728ADDA0DA4D31219267E96460494A427E4894C4E09D9F320F4B9AA') {throw 'WebView2 package mismatch'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$package=[IO.Compression.ZipFile]::OpenRead($zip)
$parts=@('lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll','runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt')
try{
    foreach ($part in $parts){
        $local=Join-Path $sdk (Split-Path $part -Leaf)
        [IO.Compression.ZipFileExtensions]::ExtractToFile($package.GetEntry($part),$local)
        $resources+="/resource:$local,$(Split-Path $part -Leaf)"
    }
} finally {$package.Dispose()}
$model=Join-Path $PSScriptRoot 'tid-shell.js'
if (!(Test-Path -LiteralPath $model)) {$model=Join-Path $PSScriptRoot '..\guard\web\assets\tid-shell.js'}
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
& $compiler @refs @resources "/win32icon:$PSScriptRoot\Drive.ico" "/resource:$PSScriptRoot\Housing.png,Housing.png" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /reference:System.Web.Extensions.dll /reference:System.Security.dll /reference:System.Net.Http.dll "/out:$target" (Join-Path $PSScriptRoot 'TIDDrive.cs')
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
