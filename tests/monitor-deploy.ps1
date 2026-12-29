# Isolated update tests with a simulated task. No Windows task changes.
$ErrorActionPreference='Stop'
$root=Join-Path $env:TEMP ('tid-monitor-deploy-'+[guid]::NewGuid().ToString('N'))
$previous=$env:LOCALAPPDATA
try{
$env:LOCALAPPDATA=$root
$dir=Join-Path $root 'Timenti\NanoKVM\Monitors'
[void][IO.Directory]::CreateDirectory($dir)
$path=(Resolve-Path "$PSScriptRoot/../windows/Update-TidMonitorAgent.ps1").Path
$script=[IO.File]::ReadAllText($path).Replace('Get-ScheduledTask','TestTask').Replace('Get-Process TIDMonitorHost','TestHost').Replace('Stop-ScheduledTask','StopTest').Replace('Start-ScheduledTask','StartTest').Replace('-lt 45000','-lt 650')
[IO.File]::WriteAllText("$root\mock.ps1",$script)
[IO.File]::WriteAllText("$root\newfile",'replacement')
[IO.File]::WriteAllText("$dir\TID-Selection.json",'{}')
[IO.File]::WriteAllText("$dir\Start-MonitorAgent.ps1",'-ListenAddress 10.1.1.2 -KvmAddress 10.1.1.1')
function TestTask {[pscustomobject]@{State='Running';Principal=@{RunLevel='Limited';LogonType='Interactive'};Actions=@(@{Execute="$r\TIDMonitorHost.exe";Arguments=''})}}
function TestHost {
 if($sim.on){$x=[pscustomobject]@{SessionId=$session;Path=$exe;StartTime=$sim.start}
 Add-Member -InputObject $x -MemberType ScriptMethod -Name WaitForExit -Value {param($n) $false}
 $x}
}
function StopTest {$sim.on=$false}
function StartTest {
 $sim.start=[datetime]::Now
 $sim.on=$true
 if($case -eq 'ok' -or [IO.File]::ReadAllText($exe) -eq 'original'){
 [IO.File]::WriteAllText($clock,($sim.start.ToUniversalTime().Ticks.ToString()+',1,2,3,4,5,6,7'))
 }
}
foreach($case in 'timeout','ok'){
 $sim=@{on=$true;start=[datetime]::Now}
 $hashes=foreach($n in 'TIDMonitorHost.exe','TIDMonitorTypes.dll','windows-monitor-agent.ps1'){
  [IO.File]::WriteAllText("$dir\$n",'original')
  (Get-FileHash -LiteralPath "$dir\$n").Hash
 }
 [IO.File]::WriteAllText("$dir\TID-Monitor-Timing.csv",'0,1,2,3,4,5,6,7')
 $a=(& "$root\mock.ps1" -From $hashes[0] -Payload "$root\newfile" -To (Get-FileHash "$root\newfile").Hash)|ConvertFrom-Json
 $expected=if($case -eq 'ok'){'committed'}else{'restored'}
 if($a.state -ne $expected -or !$sim.on){throw 'status'}
 if([IO.File]::ReadAllText("$dir\$($a.backup)\TIDMonitorHost.exe") -ne 'original'){throw 'backup'}
 if($case -eq 'timeout' -and [IO.File]::ReadAllText("$dir\TIDMonitorHost.exe") -ne 'original'){throw 'bad restore'}
}
if([IO.File]::ReadAllLines("$dir\TID-Monitor.usb")[2] -ne 'selected'){throw 'missing config'}
try{& "$root\mock.ps1" -Payload "$root\newfile" -From $hashes[0] -To $hashes[0];throw 'accepted'}catch{if($_.Exception.Message -ne 'hash'){throw}}
'OK commit + timeout restore + invalid payload'
}finally{
 $env:LOCALAPPDATA=$previous
 $p=[IO.Path]::GetFullPath($root)
 if([IO.Path]::GetDirectoryName($p) -eq $env:TEMP.TrimEnd('\') -and [IO.Path]::GetFileName($p) -match '^tid-monitor-deploy-[a-f0-9]{32}$'){Remove-Item -LiteralPath $p -Force -Recurse}
}

