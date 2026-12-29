# Register an existing, running TID monitor agent through the normal HostOnly
# approval. The storage profile, volume grants, task definition and the agent
# executable are not installer inputs and are never replaced here.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$AgentHash)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Storage\PortableKVM.Common.ps1')
$dir=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
$task='Timenti NanoKVM Monitor Capture'
$agent=Join-Path $dir 'TIDMonitorHost.exe'
$session=[Diagnostics.Process]::GetCurrentProcess().SessionId
$selection=Join-Path $dir 'TID-Selection.json'
$keyPath=Join-Path $dir 'token.dpapi'
$timing=Join-Path $dir 'TID-Monitor-Timing.csv'
$conf=Join-Path $dir 'TID-Monitor.usb'
function AgentProcesses {
    Get-Process TIDMonitorHost -ErrorAction SilentlyContinue | Where-Object {$_.SessionId -eq $session -and $_.Path -eq $agent}
}
function ValidateTask {
    $def=Get-ScheduledTask -TaskPath '\' -TaskName $task
    if ($def.Principal.RunLevel -ne 'Limited' -or $def.Principal.LogonType -notin 'Interactive','InteractiveToken' -or
        $def.Actions.Count -ne 1 -or $def.Actions[0].Execute -ne $agent -or $def.Actions[0].Arguments) {throw 'task'}
    if ($AgentHash -cnotmatch '\A[A-F0-9]{64}\z' -or (Get-FileHash -LiteralPath $agent).Hash -cne $AgentHash) {throw 'agent'}
}
function HaltAgent {
    ValidateTask
    Stop-ScheduledTask -TaskPath '\' -TaskName $task
    for ($i=0;$i -lt 50;$i++) {
        if (!(AgentProcesses)) {return}
        Start-Sleep -Milliseconds 150
    }
    throw 'stop'
}
function LaunchAgent {
    ValidateTask
    Start-ScheduledTask -TaskPath '\' -TaskName $task
    $watch=[Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Milliseconds 300
        $p=@(AgentProcesses)
        if ($p.Count -eq 1) {
            # Written only after the new instance serves an authenticated
            # topology request with a usable display. Reject stale health files.
            try {$row=[IO.File]::ReadAllText($timing)} catch {continue}
            if ($row -cmatch '\A\d+(,\d+){7}\z' -and [long]($row.Split(',')[0]) -eq $p[0].StartTime.ToUniversalTime().Ticks -and !$p[0].WaitForExit(500)) {return}
        } elseif ($watch.ElapsedMilliseconds -gt 6500) {throw 'stopped'}
    } while ($watch.ElapsedMilliseconds -lt 45000)
    throw 'health'
}
function RegisterHost {
    Assert-KvmOrdinaryUser
    $script:phase='preflight'
    foreach ($f in @($agent,$selection,$keyPath,$timing,$conf)) {
        Assert-KvmNoReparsePath $f
        if (![IO.File]::Exists($f)) {throw 'file'}
    }
    ValidateTask
    if (@(AgentProcesses).Count -ne 1) {throw 'not running'}
    $cfg=[IO.File]::ReadAllLines($conf)
    $ips=[IO.File]::ReadAllLines((Join-Path $PSScriptRoot 'usb.txt'))
    if ($cfg.Length -ne 3 -or $ips.Length -ne 2 -or $cfg[2] -cne 'selected' -or
        $cfg[0] -cne $ips[0] -or $cfg[1] -cne $ips[1]) {throw 'USB'}
    $link=[pscustomobject]@{usb_host_ipv4=$ips[0];usb_kvm_ipv4=$ips[1]}
    $adapter=Get-KvmUsbAdapter $link
    if (!$adapter) {throw 'adapter'}
    $link|Add-Member -NotePropertyName usb_interface_guid -NotePropertyValue ([string]$adapter.InterfaceGuid)
    $sel=Read-KvmJson $selection
    if ($sel.schema -ne 1 -or $sel.monitors -isnot [array] -or $sel.mirror -isnot [bool] -or
        $sel.PSObject.Properties['host_id']) {throw 'selection'}
    $cert=[IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'server.der'))
    $pending=[pscustomobject]@{usb_drive=@{link=$link;certificate=[Convert]::ToBase64String($cert);region='us-east-1'}}
    $script:phase='backup'
    $folder=Join-Path $dir ('before-pair-'+[guid]::NewGuid().ToString('N'))
    Protect-KvmDirectory $folder
    $script:backup=Split-Path $folder -Leaf
    $files=@('TID-Selection.json','token.dpapi')
    foreach ($n in $files) {
        [IO.File]::Copy("$dir\$n","$folder\$n")
    }
    $script:phase='approval'
    $grant=Connect-KvmUsbDrive $pending -HostOnly
    $script:phase='recheck'
    if ($grant.host.host_id -cnotmatch '\A[a-f0-9]{32}\z' -or $grant.monitor -cnotmatch '\A[A-Za-z0-9_-]{64}\z' -or
        !(Get-KvmUsbAdapter $link) -or @(AgentProcesses).Count -ne 1) {throw 'grant'}
    foreach ($n in $files) {
        Assert-KvmNoReparsePath "$dir\$n"
        if ((Get-FileHash -LiteralPath "$dir\$n").Hash -cne (Get-FileHash -LiteralPath "$folder\$n").Hash) {throw 'concurrent update'}
    }
    $sel | Add-Member -NotePropertyName host_id -NotePropertyValue $grant.host.host_id
    $protected=$grant.monitor|ConvertTo-SecureString -AsPlainText -Force|ConvertFrom-SecureString
    $grant=$null
    $script:phase='switch'
    HaltAgent
    try {
        Write-KvmBytesAtomic $keyPath ([Text.Encoding]::ASCII.GetBytes($protected))
        Write-KvmJson $selection $sel
        $script:phase='verify'
        LaunchAgent
        return 'committed'
    } catch {
        $script:phase='rollback'
        if (AgentProcesses) { HaltAgent }
        foreach ($n in $files) {
            Write-KvmBytesAtomic "$dir\$n" ([IO.File]::ReadAllBytes("$folder\$n"))
            if ((Get-FileHash -LiteralPath "$dir\$n").Hash -cne (Get-FileHash -LiteralPath "$folder\$n").Hash) {throw 'restore'}
        }
        LaunchAgent
        return 'restored'
    }
}
$phase='user'
$backup=''
try {$result=RegisterHost} catch {$result='failed'}
[pscustomobject]@{state=$result;step=$phase;backup=$backup}|ConvertTo-Json -Compress

