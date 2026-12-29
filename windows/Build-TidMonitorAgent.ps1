# Compile once, never at logon. The display API and pointer mapping are the
# exact same sources used by setup's configuration/diagnostic scripts.
param([Parameter(Mandatory)][string]$OutFile,[string]$SourceRoot=$PSScriptRoot,
      [string]$TestSource)
$ErrorActionPreference='Stop'
function EmbeddedType([string]$file,[string]$expected){
 $src=[IO.File]::ReadAllText((Join-Path $SourceRoot $file))
 $m=[regex]::Matches($src,"(?ms)^\s*Add-Type -TypeDefinition @'\r?\n(.*?)^'@")
 if($m.Count -ne 1 -or !$m[0].Groups[1].Value.Contains($expected)){throw "Missing type in $file"}
 $m[0].Groups[1].Value
}
$dest=[IO.Path]::GetFullPath($OutFile)
if([IO.File]::Exists($dest)){throw 'Build in a fresh directory'}
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest))
$tmp=Join-Path ([IO.Path]::GetDirectoryName($dest)) ('obj-'+[guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($tmp)
try{
 $files=foreach($name in 'NanoKVM-Projector.cs','TIDDisplaySession.cs','TIDMonitorAgent.cs','TidClipboard.cs'){
  (Resolve-Path -LiteralPath (Join-Path $SourceRoot $name)).Path
 }
 [IO.File]::WriteAllText("$tmp\Mouse.cs",(EmbeddedType 'windows-monitor-agent.ps1' 'class NanoMonitorMouse'))
 [IO.File]::WriteAllText("$tmp\Layout.cs",(EmbeddedType 'NanoKVM-DisplayTopology.ps1' 'class NanoKvmDisplayLayout'))
 $files+=@("$tmp\Mouse.cs","$tmp\Layout.cs")
 $opts=@('/nologo','/warnaserror+','/platform:x64','/optimize+',"/out:$dest",'/r:System.Windows.Forms.dll,System.Drawing.dll,System.Security.dll,System.Web.Extensions.dll')
 if($TestSource){$files+=(Resolve-Path -LiteralPath $TestSource).Path;$opts+=@('/target:exe','/main:TidMonitorTests')}
 else{$opts+=@('/target:winexe','/main:TidMonitorAgent')}
 & "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" @opts @files
 if($LASTEXITCODE -or ![IO.File]::Exists($dest)){throw 'Agent build failed'}
 (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
}finally{
 foreach($name in 'Mouse.cs','Layout.cs'){[IO.File]::Delete((Join-Path $tmp $name))}
 [IO.Directory]::Delete($tmp)
}

