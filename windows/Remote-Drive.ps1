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
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$meta=Join-Path $env:WINDIR 'System32\WinMetadata'
$lib=Join-Path $env:WINDIR 'Microsoft.NET\assembly\GAC_MSIL'
$refs=@("$meta\Windows.Security.winmd","$meta\Windows.Foundation.winmd")
foreach ($name in 'System.Runtime','System.Runtime.WindowsRuntime') {
    $refs+=(Get-ChildItem "$lib\$name\*\$name.dll" | Select-Object -First 1).FullName
}
$refs=@($refs|ForEach-Object { "/reference:$_" })
& $compiler @refs @resources "/win32icon:$PSScriptRoot\Drive.ico" "/resource:$PSScriptRoot\Housing.png,Housing.png" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /reference:System.Web.Extensions.dll /reference:System.Security.dll /reference:System.Net.Http.dll "/out:$target" (Join-Path $PSScriptRoot 'TIDDrive.cs')
if ($LASTEXITCODE) {throw 'Не удалось собрать TID Drive. Закройте предыдущую версию.'}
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
