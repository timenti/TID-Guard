# Exercise the real GUI launcher in a temporary profile. The copied installer
# uses mock scheduler operations and a readiness file instead of a listener.
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$base=Join-Path $env:TEMP ('tid-monitor-test-'+[guid]::NewGuid().ToString('N'))
$previousAppData=$env:LOCALAPPDATA
try {
$env:LOCALAPPDATA=$base
$agentDir=Join-Path $base 'Timenti\NanoKVM\Monitors'
[void][IO.Directory]::CreateDirectory($agentDir)
$source=Join-Path $base 'resources'
[void][IO.Directory]::CreateDirectory($source)
Copy-Item windows/NanoKVM-DisplayTopology.ps1,windows/NanoKVM-Projector.cs,windows/MonitorInventory.ps1,windows/Install-WindowsPortable.ps1 -Destination $source
$installPath="$source\Install-WindowsPortable.ps1"
$raw=[IO.File]::ReadAllText($installPath)
foreach ($cmd in @('Stop-ScheduledTask','Get-ScheduledTask','Start-ScheduledTask','Set-ScheduledTask','Get-NetTCPConnection')) {$raw=$raw.Replace($cmd,'Mock'+$cmd)}
[IO.File]::WriteAllText($installPath,$raw)
$agent=[IO.File]::ReadAllText((Resolve-Path 'windows/windows-monitor-agent.ps1'))
$agent=$agent.Substring(0,$agent.IndexOf('$listener.Start()'))+'Get-ProjectionReport | Out-Null; [IO.File]::WriteAllText("$PSScriptRoot\test","OK"); Start-Sleep -Seconds 30'
[IO.File]::WriteAllText("$source\windows-monitor-agent.ps1",$agent)
('t'*43)|ConvertTo-SecureString -AsPlainText -Force|ConvertFrom-SecureString|Set-Content "$agentDir\token.dpapi" -Encoding ASCII
$init=[IO.File]::ReadAllText("$source\Install-WindowsPortable.ps1")
$init=$init.Substring($init.IndexOf('$credential = Get-Content'))
$init=$init.Substring(0,$init.IndexOf("'@ | Set-Content")).Replace('__USB_WINDOWS__','10.1.1.100').Replace('__USB_KVM__','10.1.1.1')
[IO.File]::WriteAllText("$agentDir\Start-MonitorAgent.ps1",$init)
$mock=@{}
$mock.Action=@([pscustomobject]@{Execute='old'})
$mock.Agent=$null
$mock.Old=$true
function MockGet-ScheduledTask($TaskName){[pscustomobject]@{Actions=$mock.Action}}
function MockSet-ScheduledTask($TaskName,$Action,$ErrorAction){$mock.Action=@($Action)}
function MockGet-NetTCPConnection($LocalPort,$State,$ErrorAction){if($mock.Old -or (Test-Path "$agentDir\test")){return $true}}
function MockStop-ScheduledTask($TaskName,$ErrorAction){
 $mock.Old=$false
 if($mock.Agent -and !$mock.Agent.HasExited){$mock.Agent.Kill();$mock.Agent.WaitForExit()}
 [IO.File]::Delete("$agentDir\test")
}
function MockStart-ScheduledTask($TaskName){
 $f=$mock.Action[0].Execute
 if($f -eq 'old'){$mock.Old=$true;return}
 if($f -ne "$agentDir\TIDMonitorHost.exe"){throw 'unexpected target'}
 $mock.Agent=Start-Process -FilePath $f -WindowStyle Hidden -PassThru
}
try{
 & "$source\Install-WindowsPortable.ps1" -Upgrade
 if($mock.Old -or !(Test-Path "$agentDir\test")){throw 'Agent not running'}
 $child=Get-CimInstance Win32_Process -Filter "ParentProcessId=$($mock.Agent.Id)"
 if($child.Name -ne 'powershell.exe' -or (Get-Process -Id $child.ProcessId).MainWindowHandle -ne 0){throw 'Window visible'}
 MockStop-ScheduledTask
 Start-Sleep -Milliseconds 250
 if(Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue){throw 'child alive'}
 'Console-free task lifetime OK'
 $mock.Action=@([pscustomobject]@{Execute='old'})
 $mock.Old=$true
 function MockStart-ScheduledTask($TaskName){ if ($mock.Action[0].Execute -ne 'old'){throw 'mock failure'};$mock.Old=$true}
 try {& "$source\Install-WindowsPortable.ps1" -Upgrade;throw 'Expected error'}catch{ if($_.Exception.Message -ne 'TID_TASK_START'){throw} }
 if(!$mock.Old){throw 'rollback failed'}
 'Task rollback OK'
 function MockSet-ScheduledTask($TaskName,$Action,$ErrorAction){throw 'mock permission error'}
 $inputReader=[Console]::In
 try {
     [Console]::SetIn([IO.StringReader]::new('36'))
     try {& "$source\Install-WindowsPortable.ps1" -Upgrade -HostTaskUpdate;throw 'Expected cancellation'}
     catch {if($_.Exception.Message -ne 'TID_TASK_CANCEL'){throw}}
     if(!$mock.Old){throw 'Running agent stopped after cancellation'}
     [Console]::SetIn([IO.StringReader]::new('31'))
     try {& "$source\Install-WindowsPortable.ps1" -Upgrade -HostTaskUpdate;throw 'Expected profile check'}
     catch {if($_.Exception.Message -ne 'TID_TASK_CODE31'){throw}}
     if(!$mock.Old){throw 'Running agent stopped after profile mismatch'}
     'Declined prompt and wrong profile leave agent running'
 } finally { [Console]::SetIn($inputReader) }
}finally{MockStop-ScheduledTask}
} finally {
    Pop-Location
    $env:LOCALAPPDATA=$previousAppData
    if ((Split-Path $base -Parent) -eq $env:TEMP -and (Split-Path $base -Leaf) -match '^tid-monitor-test-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $base -Recurse -Force
    }
}
