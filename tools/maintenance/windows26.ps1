# Windows Framework build checks. Do not start the applications.
param([Parameter(Mandatory=$true)][string]$Out,[Parameter(Mandatory=$true)][string]$Sdk)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$dest=(Resolve-Path -LiteralPath $Out).Path
if((Get-ChildItem -LiteralPath $dest -Force).Count){throw 'Empty build directory required'}
$compiler=Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$opts=@('/nologo','/warnaserror+','/platform:x64','/optimize+','/target:winexe','/r:System.Windows.Forms.dll,System.Drawing.dll,System.Security.dll,System.Net.Http.dll,System.Web.Extensions.dll,System.IO.Compression.dll,System.IO.Compression.FileSystem.dll')
$sdkHashes=@{Core='E6C517412C245C0F0D65FC494D4F7BF883EBA3CFD7023C3F66CC1FE774EC0A22'
    WinForms='362EDE7ADC427FF631CD313418D6D331C01EB1F7874A5CA54911130739792145'}
foreach ($key in $sdkHashes.Keys) {
    $file=(Resolve-Path -LiteralPath (Join-Path $Sdk "Microsoft.Web.WebView2.$key.dll")).Path
    if((Get-FileHash -LiteralPath $file).Hash -ne $sdkHashes[$key]){throw 'Wrong SDK'}
    Copy-Item -LiteralPath $file -Destination $dest
    $opts+="/r:$file"
}
& $compiler @opts "/out:$dest\Drive.exe" "$root\windows\TIDDrive.cs"
if ($LASTEXITCODE){throw 'Drive compile'}
& $compiler @opts "/out:$dest\Host.exe" /define:TID_HOST "$root\windows\TIDDrive.cs" "$root\windows\TIDHost.cs"
if ($LASTEXITCODE){throw 'Host compile'}
'Drive and Host source builds OK (without installation resources)'
& "$root\tests\drive-wake.ps1" -Executable "$dest\Drive.exe"
& "$root\tests\host-layout.ps1" -Build "$dest\Host.exe" -WorkerOnly
$null=& "$root\windows\Build-TidMonitorAgent.ps1" -OutFile "$dest\Agent.exe"
$null=& "$root\windows\Build-TidMonitorAgent.ps1" -OutFile "$dest\AgentTests.exe" -TestSource "$root\tests\TidMonitorTests.cs"
'Monitor agent and isolated harness build OK'
& "$dest\AgentTests.exe"
if ($LASTEXITCODE){throw 'Monitor tests failed'}
& $compiler /nologo /warnaserror+ /codepage:65001 /target:library /platform:x64 /optimize+ "/out:$dest\TID-Projection.dll" /reference:System.Drawing.dll /reference:System.Windows.Forms.dll "$root\windows\NanoKVM-Projector.cs"
if ($LASTEXITCODE){throw 'Projection compile'}
& $compiler /nologo /warnaserror+ /codepage:65001 /target:exe /platform:x64 /optimize+ "/out:$dest\TID-HostBridge.exe" /reference:System.Web.Extensions.dll /reference:System.Security.dll "$root\windows\Storage\HostBridge.cs"
if ($LASTEXITCODE){throw 'Bridge compile'}
$probe=& "$dest\TID-HostBridge.exe" --self-test
if ($LASTEXITCODE){throw 'Storage bridge self-test failed'}
$result=$probe | ConvertFrom-Json
if (!$result.ok -or !$result.fixture_cleaned -or $result.tests.Count -lt 20){throw 'Incomplete bridge checks'}
foreach ($test in $result.tests) { "Bridge OK $test" }
