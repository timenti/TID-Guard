# Same-user upgrade of the active monitor task. Roll back unless a real
# authenticated topology read succeeds against the new process before the deadline.
param([string]$Payload,[string]$From,[string]$To)
$ErrorActionPreference='Stop'
$r=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
$task='Timenti NanoKVM Monitor Capture'
$n='TIDMonitorHost.exe'
$exe=Join-Path $r $n
$clock=Join-Path $r 'TID-Monitor-Timing.csv'
$conf=Join-Path $r 'TID-Monitor.usb'
$session=[Diagnostics.Process]::GetCurrentProcess().SessionId
function Regular($p){if([IO.File]::GetAttributes($p) -band 1024){throw 'link'}}
function Check($p,$h){
 Regular $p
 if($h -cnotmatch '^[A-F0-9]{64}$' -or (Get-FileHash -LiteralPath $p).Hash -cne $h){throw 'hash'}
}
function Config{
 $cfg=Get-ScheduledTask -TaskName $task -TaskPath '\'
 if($cfg.Principal.RunLevel -ne 'Limited' -or $cfg.Principal.LogonType -notin 'Interactive','InteractiveToken' -or $cfg.Actions.Count -ne 1 -or $cfg.Actions[0].Execute -ne $exe -or $cfg.Actions[0].Arguments){throw 'task'}
}
function Active {Get-Process TIDMonitorHost -ErrorAction SilentlyContinue|Where-Object {$_.SessionId -eq $session -and $_.Path -eq $exe}}
function Halt {
 Config
 Stop-ScheduledTask -TaskName $task -TaskPath '\'
 for($i=0;$i -lt 50;$i++){
  if(!(Active)){return}
  Start-Sleep -Milliseconds 150
 }
 throw 'stop'
}
function Launch {
 Config
 Start-ScheduledTask -TaskName $task -TaskPath '\'
 $limit=[Diagnostics.Stopwatch]::StartNew()
 do{
  Start-Sleep -Milliseconds 300
  $live=@(Active)
  if($live.Count -eq 1){
   $row=[IO.File]::ReadAllText($clock)
   if($row -match '^\d+(,\d+){7}$' -and [long]($row.Split(',')[0]) -eq $live[0].StartTime.ToUniversalTime().Ticks -and !$live[0].WaitForExit(550)){return $row}
  }elseif($limit.ElapsedMilliseconds -gt 5500){throw 'exit'}
 }while($limit.ElapsedMilliseconds -lt 45000)
 throw 'health'
}
Regular $r
Regular $clock
Regular "$r\TID-Selection.json"
Config
if(@(Active).Count -ne 1){throw 'session'}
Check $Payload $To
Check $exe $From
$had=[IO.File]::Exists($conf)
$dir=Join-Path $r ('before-agent-'+[guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($dir)
$bak=Join-Path $dir $n
[IO.File]::Copy($exe,$bak)
Check $bak $From
if($had){
 Regular $conf
 if([IO.File]::ReadAllLines($conf)[2] -ne 'selected'){throw 'policy'}
 [IO.File]::Copy($conf,"$dir\TID-Monitor.usb")
}else{
 $runner=Join-Path $r 'Start-MonitorAgent.ps1'
 Regular $runner
 $matchesIp=[regex]::Matches([IO.File]::ReadAllText($runner),"-ListenAddress\s+'?([0-9.]+)'?\s+-KvmAddress\s+'?([0-9.]+)'?")
 if($matchesIp.Count -ne 1){throw 'address'}
 $ip=@($matchesIp[0].Groups[1].Value,$matchesIp[0].Groups[2].Value,'selected')
}
$new=Join-Path $dir 'update.exe'
[IO.File]::Copy($Payload,$new)
Check $new $To
Check $exe $From
Halt
try{
 if(!$had){[IO.File]::WriteAllLines($conf,[string[]]$ip,[Text.Encoding]::ASCII)}
 Regular $exe
 [IO.File]::Copy($new,$exe,$true)
 Check $exe $To
 $time=Launch
 $state='committed'
}catch{
 if(Active){Halt}
 Check $bak $From
 Regular $exe
 [IO.File]::Copy($bak,$exe,$true)
 Check $exe $From
 if(!$had){[IO.File]::Delete($conf)}
 $time=Launch
 $state='restored'
}
[pscustomobject]@{state=$state;backup=(Split-Path $dir -Leaf);timing=$time;hash=(Get-FileHash -LiteralPath $exe).Hash}|ConvertTo-Json -Compress

