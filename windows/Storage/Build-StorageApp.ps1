# Build only. The caller installs the mount and reports runtime readiness separately.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$SourceRoot = $PSScriptRoot,
    [string]$SdkPackage
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$sdkVersion = '1.0.3719.77'
# Official Microsoft.Web.WebView2 NuGet package, downloaded and hashed 2026-12-02.
$sdkSHA256 = '2f6be3a10a1a8d6d1fde986af4131dab344f8181fffe75590824e0f4b037ed73'
$sdkURL = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3719.77/microsoft.web.webview2.1.0.3719.77.nupkg'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$source = Join-Path $SourceRoot 'StorageApp.cs'
if (-not [Environment]::Is64BitOperatingSystem) { throw 'KVM Storage requires 64-bit Windows.' }
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw '.NET Framework 4.8 compiler was not found. The Explorer mount can still be used.' }
if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw 'StorageApp.cs was not found in the Windows connection package.' }
$framework = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -Name Release -ErrorAction Stop
if ([int]$framework.Release -lt 528040) { throw 'KVM Storage requires .NET Framework 4.8 or newer.' }

$scratchRoot = Join-Path ([IO.Path]::GetTempPath()) ('PortableKVM-WebView2-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($scratchRoot)
try {
    if ([string]::IsNullOrWhiteSpace($SdkPackage)) {
        $SdkPackage = Join-Path $scratchRoot 'webview2.nupkg'
        $sdkCurl = Join-Path $env:WINDIR 'System32\curl.exe'
        if (Test-Path -LiteralPath $sdkCurl -PathType Leaf) {
            # Use Windows' TLS/network stack consistently with the dependency
            # installer. Do not retry a failed curl transfer through another TLS client.
            $sdkDownloadPreference = $ErrorActionPreference
            try {
                # Windows PowerShell 5 can turn native stderr into terminating
                # errors before curl finishes its own bounded retries.
                $ErrorActionPreference = 'Continue'
                $sdkCurlOutput = & $sdkCurl --fail --location --retry 2 --connect-timeout 10 --max-time 180 --silent --show-error --proto '=https' --proto-redir '=https' --output $SdkPackage $sdkURL 2>&1
                $sdkCurlExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $sdkDownloadPreference
            }
            if ($sdkCurlExit -ne 0) { throw ('WebView2 SDK download failed (curl exit ' + $sdkCurlExit + '): ' + ($sdkCurlOutput -join [Environment]::NewLine)) }
        } else {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri $sdkURL -OutFile $SdkPackage -TimeoutSec 180
        }
    }
    $actualHash = (Get-FileHash -LiteralPath $SdkPackage -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $sdkSHA256) { throw 'WebView2 SDK integrity check failed; the downloaded package will not be used.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $sdkRoot = Join-Path $scratchRoot 'sdk'
    [IO.Compression.ZipFile]::ExtractToDirectory([IO.Path]::GetFullPath($SdkPackage), $sdkRoot)
    $core = Join-Path $sdkRoot 'lib\net462\Microsoft.Web.WebView2.Core.dll'
    $forms = Join-Path $sdkRoot 'lib\net462\Microsoft.Web.WebView2.WinForms.dll'
    $loader = Join-Path $sdkRoot 'runtimes\win-x64\native\WebView2Loader.dll'
    foreach ($required in @($core, $forms, $loader)) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) { throw 'The verified WebView2 SDK is missing a required x64 component.' }
    }
    $exe = Join-Path $scratchRoot 'StorageApp.exe'
    $manifestPath = Join-Path $scratchRoot 'StorageApp.manifest'
    $manifest = @'
<?xml version="1.0" encoding="utf-8"?>
<assembly manifestVersion="1.0" xmlns="urn:schemas-microsoft-com:asm.v1">
  <assemblyIdentity version="1.0.0.0" name="PortableKVM.StorageApp"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges><requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security></trustInfo>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
    <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2,PerMonitor</dpiAwareness>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
  </windowsSettings></application>
</assembly>
'@
    [IO.File]::WriteAllText($manifestPath, $manifest, (New-Object Text.UTF8Encoding($false)))
    $compileArgs = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001', '/utf8output',
        ('/out:' + $exe), ('/win32manifest:' + $manifestPath), '/reference:System.dll', '/reference:System.Core.dll',
        '/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll', '/reference:System.Web.Extensions.dll',
        ('/reference:' + $core), ('/reference:' + $forms), $source)
    $compilerOutput = & $compiler @compileArgs 2>&1
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw ('KVM Storage compilation failed: ' + ($compilerOutput -join [Environment]::NewLine)) }
    $config = @'
<?xml version="1.0" encoding="utf-8"?>
<configuration><startup><supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8"/></startup><runtime><AppContextSwitchOverrides value="Switch.System.IO.UseLegacyPathHandling=false;Switch.System.IO.BlockLongPaths=false"/></runtime></configuration>
'@
    $configPath = Join-Path $scratchRoot 'StorageApp.exe.config'
    [IO.File]::WriteAllText($configPath, $config, (New-Object Text.UTF8Encoding($false)))
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetFullPath($OutputDirectory))
    # Copy the executable last. Do not disturb a previously working build on compiler failure.
    foreach ($inputPath in @($core, $forms, $loader, $configPath, $exe)) {
        $destination = Join-Path $OutputDirectory ([IO.Path]::GetFileName($inputPath))
        if ((Test-Path -LiteralPath $destination -PathType Leaf) -and
            (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $inputPath -Algorithm SHA256).Hash) { continue }
        $staged = $destination + '.new'
        Copy-Item -LiteralPath $inputPath -Destination $staged -Force
        Move-Item -LiteralPath $staged -Destination $destination -Force
    }
    [PSCustomObject]@{ executable = (Join-Path $OutputDirectory 'StorageApp.exe'); sdk_version = $sdkVersion; sdk_sha256 = $sdkSHA256; compiled = $true }
}
finally {
    if (Test-Path -LiteralPath $scratchRoot) { Remove-Item -LiteralPath $scratchRoot -Recurse -Force }
}
