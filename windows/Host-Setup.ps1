[CmdletBinding()]
param([ValidateSet('Check','Connect','Inventory','Apply')][string]$Action='Check')
$ErrorActionPreference='Stop'
$root=Join-Path $env:LOCALAPPDATA 'PortableKVM'
$source=Join-Path $PSScriptRoot 'Storage'
$path=Join-Path $root 'profile.dpapi'
$statusPath=Join-Path $root 'runtime\status.json'
$stop=Join-Path $root 'runtime\stop.request'
$step='CHECK'
$agentDir=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
$screenPath=Join-Path $agentDir 'TID-Selection.json'
$monitorTask='Timenti NanoKVM Monitor Capture'
$bridge=$false
$saved=$null
$changed=$false
$newProcess=$null
function Signal([string]$event) {
    [Console]::Out.WriteLine('TID '+$event)
    [Console]::Out.Flush()
}
$showCode={
    param($number)
    if ($number -eq 'INSTALL') { Signal 'INSTALL' }
    elseif ($number -cmatch '^ROOTS [A-Z]:( [A-Z]:){0,25}$') {
        Signal $number
        if ([Console]::In.ReadLine() -cne 'ALLOW') {throw 'USB pairing cancelled.'}
        Signal 'PAIR'
    } elseif ($number -cmatch '^[0-9]{6}$') { Signal ('CODE '+$number) }
    else { throw 'Unexpected confirmation' }
}
function Launch-Controller {
    $exe=Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $argsController=@('-NoProfile','-ExecutionPolicy','RemoteSigned','-WindowStyle','Hidden','-File',(Join-Path $root 'scripts\Start-PortableKVM.ps1'))
    return Start-KvmProcess $exe $argsController
}
function Stop-Controller($process) {
    if (!$process -or $process.HasExited) { return }
    if (Test-Path -LiteralPath $stop) { throw 'busy' }
    Write-KvmJson $stop @{purpose='usb-update';requested_utc=[datetime]::UtcNow.ToString('o')}
    try { if (!$process.WaitForExit(26000)) { throw 'draining' } }
    finally { if ([IO.File]::Exists($stop)) { [IO.File]::Delete($stop) } }
}

function Read-CurrentStatus {
    if (![IO.File]::Exists($statusPath)) {return}
    $state=Read-KvmJson $statusPath
    if (([DateTime]::UtcNow-[IO.File]::GetLastWriteTimeUtc($statusPath)).TotalSeconds -gt 20) {return}
    if (!(Get-KvmOwnedProcess $state.supervisor)) {return}
    return $state
}
function Test-ReadableDrive($state,[string]$letter,[bool]$bridge) {
    if (!$state -or $letter -cnotmatch '^[A-Z]:$' -or !$state.mount -or $state.mount.drive -ne $letter -or
        $state.mount.mode -ne 'usb' -or $state.mount.status -ne 'mounted' -or !(Get-KvmOwnedProcess $state.mount.process)) {return $false}
    if ($bridge -and !@($state.hosts|Where-Object {$_.status -eq 'running' -and (Get-KvmOwnedProcess $_.process)}).Count) {return $false}
    return $true
}
function Wait-Drive([string]$letter,[bool]$bridge,[int]$worker=0) {
    Signal 'VERIFY'
    $probe=@{}
    for ($i=0;$i -lt 80;$i++) {
        Start-Sleep -Milliseconds 500
        $s=Read-CurrentStatus
        if (!$s -or ($worker -and $s.supervisor.pid -ne $worker)) {continue}
        if (!(Test-ReadableDrive $s $letter $bridge)) {continue}
        if ((Get-KvmRootStatus $probe ($letter+'\') $s.mount.process.pid) -eq 'mounted') {
            Signal ('READY '+$letter)
            return
        }
    }
    throw 'Drive not ready'
}

function Get-HostCatalog {
    Add-Type -AssemblyName System.Windows.Forms,System.Drawing
    . (Join-Path $PSScriptRoot 'MonitorInventory.ps1')
    & (Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1') -Action List | Out-Null
    $layout=[NanoKvmDisplayLayout]::Read()
    $displays=@([NanoKvmDisplayLayout]::Screens($layout))
    $output=Join-Path $agentDir 'hdmi-output.txt'
    $preferred=if ([IO.File]::Exists($output)) {[IO.File]::ReadAllText($output).Trim()} else {''}
    $monitors=Get-NanoKvmInventory $layout $displays ([Windows.Forms.Screen]::AllScreens) $preferred -Physical
    $rows=@()
    $choices=@{}
    $allow=$null
    if ([IO.File]::Exists($screenPath)) {$allow=Read-KvmJson $screenPath}
    $canMirror=$monitors.Entries.Count -gt 1 -and !@($monitors.Entries|Where-Object {$_.Identity.Contains('|')}).Count
    foreach ($entry in $monitors.Entries) {
        $key=Get-TidDisplayId $entry.Identity
        $enabled=$entry.Hdmi -or ($bridge -and (!$allow -or $key -in $allow.monitors))
        $detail=('{0} × {1}' -f $entry.Bounds.Width,$entry.Bounds.Height)
        $name=$entry.Name
        if ($entry.Hdmi){
            $name=if ($canMirror){'Отдельный экран NanoKVM Pro'}else{'NanoKVM Pro'}
            $enabled=!$canMirror -or !(Get-KvmProperty $allow 'mirror' $true)
            $detail=if ($canMirror){'Дополнительный рабочий стол'}else{'Прямой сигнал HDMI'}
        }
        $rows+=@{id=$key;name=$name;detail=$detail;hdmi=$entry.Hdmi;locked=($entry.Hdmi -and !$canMirror);selected=$enabled}
    }
    $drive=if ($profile){[string]$profile.drive}else{''}
    $allowed=@()
    if ($bridge) {$allowed=@($device.host.roots)}
    foreach ($disk in @(Get-KvmApprovedRoots $drive -Details | Sort-Object path)) {
        $key='d'+(Get-KvmStableId ($disk.path+'|'+$disk.volumeSerial))
        $old=@($allowed|Where-Object {$_.path -eq $disk.path -and $_.volumeSerial.Replace('-','') -eq $disk.volumeSerial})
        $detail=$disk.description
        $disk.Remove("description")
        $choices[$key]=if ($old.Count){$old[0]}else{$disk}
        $rows+=@{id=$key;name=('Диск '+$disk.display_label);detail=$detail;locked=$false;selected=($old.Count -gt 0)}
    }
    $stamp=Get-KvmStableId (($rows|ForEach-Object {$_.id+'-'+$_.selected}) -join ',')
    return @{data=@{rows=$rows;stamp=$stamp;paired=$bridge};roots=$choices;prior=$allowed}
}
function Wait-Host([bool]$needDisks){
    for($i=0;$i -lt 35;$i++){
        Start-Sleep -Milliseconds 700
        $state=Read-CurrentStatus
        if (!$state) {continue}
        $online=@($state.hosts|Where-Object {$_.status -eq 'running' -and (Get-KvmOwnedProcess $_.process)}).Count
        if ($needDisks -ne ($online -gt 0)) {continue}
        if ((Get-ScheduledTask -TaskName $monitorTask).State -eq 'Running' -and
            (Get-NetTCPConnection -LocalAddress $ips[0] -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) {return}
    }
    throw 'Host unavailable'
}
function Set-Resources {
    $script:step='INVENTORY'
    $catalog=Get-HostCatalog
    if ($Action -eq 'Inventory') {
        $json=ConvertTo-Json -Compress -Depth 5 -InputObject $catalog.data
        Signal ('ITEMS '+[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
        return
    }
    $script:step='STALE'
    $choice=Read-KvmJson (Join-Path $PSScriptRoot 'selection.json')
    $ids=@($choice.ids)
    $keys=@($catalog.data.rows|Where-Object {!$_.locked}|ForEach-Object {$_.id})
    if ($choice.stamp -cne $catalog.data.stamp -or @($ids|Where-Object {$_ -cnotin $keys}).Count -or
        @($ids|Sort-Object -Unique).Count -ne $ids.Count) {throw 'Inventory changed'}
    $selected=@($ids|Where-Object {$_ -like 'd*'}|ForEach-Object {$catalog.roots[$_]})
    $hdmi=@($catalog.data.rows|Where-Object {(Get-KvmProperty $_ 'hdmi' $false) -and !$_.locked})
    $mirror=$hdmi.Count -eq 1 -and $hdmi[0].id -notin $ids
    $screenIds=@($ids|Where-Object {$_ -like 'm*' -and (!$hdmi.Count -or $_ -ne $hdmi[0].id)})
    if ($mirror -and !$screenIds.Count) {throw 'No source for mirror'}
    $settings=@{schema=1;monitors=$screenIds;mirror=$mirror}
    $script:step='APPLY'
    $restoreBinding=$false
    $grant=$null
    if (!$bridge) {
        if (Get-ScheduledTask -TaskName $monitorTask -ErrorAction SilentlyContinue) {throw 'Unmanaged agent'}
        $script:step='PAIR'
        Signal 'PAIR'
        $pending=[pscustomobject]@{usb_drive=@{link=$link;certificate=$public;region='us-east-1'}}
        $grant=Connect-KvmUsbDrive $pending $showCode -HostOnly
        $settings.host_id=$grant.host.host_id
        $script:step='STALE'
        if (!(Get-KvmUsbAdapter $link) -or (Get-HostCatalog).data.stamp -cne $choice.stamp) {throw 'Recheck'}
    } elseif (Get-KvmProperty $device.host 'tid_host' $false) {$settings.host_id=$device.host.host_id}
    elseif ([IO.File]::Exists($screenPath)) {
        # A paired monitor on a pre-TID storage bridge has its own USB grant.
        # Editing the display list must not detach it or use the storage ID.
        $script:step='BINDING'
        $current=Read-KvmJson $screenPath
        $priorId=Get-KvmProperty $current 'host_id' ''
        if(!$priorId -and $paired -and $device.usb_drive.certificate -ceq $public){
            # Only a recent selection backup on this PC. Never use a storage ID.
            $history=Join-Path $root 'previous'
            if([IO.Directory]::Exists($history) -and !([IO.File]::GetAttributes($history) -band 1024)){
                $item=Get-ChildItem -LiteralPath $history -Directory -Filter 'host-*' |
                    Where-Object { !($_.Attributes -band 1024) -and $_.Name -cmatch '^host-[0-9a-f]{32}$' } |
                    Sort-Object CreationTimeUtc -Descending | Select-Object -First 1
                if($item -and $item.CreationTimeUtc -gt [datetime]::UtcNow.AddDays(-1)){
                    $file=Join-Path $item.FullName 'monitors.json'
                    if([IO.File]::Exists($file) -and !([IO.File]::GetAttributes($file) -band 1024)){
                        $prior=Read-KvmJson $file
                        $priorId=Get-KvmProperty $prior 'host_id' ''
                        if($priorId){
                            if($prior.schema -ne 1 -or $current.schema -ne 1 -or !$prior.monitors.Count -or
                               @($prior.monitors|Where-Object {$_ -cnotmatch '^m[a-f0-9]{20}$' -or $_ -cnotin $current.monitors}).Count){throw 'Wrong selection'}
                            $restoreBinding=$true
                        }
                    }
                }
            }
        }
        if($priorId -and $priorId -cnotmatch '\A[a-f0-9]{32}\z'){throw 'Invalid pairing'}
        if ($priorId -cmatch '\A[a-f0-9]{32}\z') {$settings.host_id=$priorId}
    }
    $script:step='VERSION'
    $installed=Join-Path $agentDir 'TIDMonitorHost.exe'
    if([IO.File]::Exists($installed)){
        $existing=[Reflection.AssemblyName]::GetAssemblyName($installed).Version
        $offered=[Reflection.AssemblyName]::GetAssemblyName((Join-Path $PSScriptRoot 'TIDMonitorHost.exe')).Version
        if($existing -gt $offered){throw 'Earlier installer'}
    }
    $script:step='APPLY'
    $backup=Join-Path $root ('previous\host-'+[guid]::NewGuid().ToString('N'))
    Protect-KvmDirectory $backup
    if ($profile) {[IO.File]::Copy($path,(Join-Path $backup 'profile.dpapi'))}
    $hadChoice=[IO.File]::Exists($screenPath)
    if ($hadChoice) {[IO.File]::Copy($screenPath,(Join-Path $backup 'monitors.json'))}
    $restart=$false
    $worker=$null
    $startFile=Join-Path $root 'scripts\Start-PortableKVM.ps1'
    $modified=$false
    try {
        if ($bridge) {
            $different=($selected.Count -ne $catalog.prior.Count) -or @($selected|Where-Object {$_.id -notin @($catalog.prior|ForEach-Object {$_.id})}).Count
            if ($different) {
                $script:step='IDLE'
                [IO.File]::Copy($startFile,(Join-Path $backup 'Start-PortableKVM.ps1'))
                if ($saved) {
                    if ($saved.mount -and !(Test-KvmMountIdle $profile $saved.mount.process)) { throw 'busy' }
                    Stop-Controller (Get-KvmOwnedProcess $saved.supervisor)
                }
                $restart=$true
                $device.host.roots=$selected
                $device.host|Add-Member -NotePropertyName export_auto -NotePropertyValue $false -Force
                Write-KvmProtectedJson $path $profile
                [IO.File]::Copy((Join-Path $source 'Start-PortableKVM.ps1'),$startFile,$true)
            }
        }
        $script:step='APPLY'
        Signal 'INSTALL'
        [void][IO.Directory]::CreateDirectory($agentDir)
        Write-KvmJson $screenPath $settings
        $modified=$true
        if (!$bridge) {
            $newId=if ($profile){$device.device_id}else{Get-KvmStableId $public}
            $grant.host|Add-Member -NotePropertyName roots -NotePropertyValue $selected -Force
            $grant.host|Add-Member -NotePropertyName tid_host -NotePropertyValue $true
            $bundle=[pscustomobject]@{schema=1;device_id=$newId;label='Portable KVM';dependencies=$dependencies;host=$grant.host}
            $monitorFile=Join-Path $PSScriptRoot 'monitor-pairing.token'
            [IO.File]::WriteAllText($monitorFile,$grant.monitor)
            try {
                & (Join-Path $source 'Install-PortableKVM.ps1') -HostGrant $bundle -WithMonitors -MonitorTokenFile $monitorFile -ShowCode $showCode -NoStart
            } finally { [IO.File]::Delete($monitorFile) }
            $worker=Launch-Controller
        } else {
            if ($restart -or !$saved) {$worker=Launch-Controller}
            if ($restoreBinding -or !(Test-Path -LiteralPath (Join-Path $agentDir 'TID-Monitor.usb') -PathType Leaf) -or
                !(Test-Path -LiteralPath (Join-Path $agentDir 'TIDMonitorHost.exe') -PathType Leaf) -or
                (Get-FileHash (Join-Path $agentDir 'TIDMonitorHost.exe')).Hash -ne (Get-FileHash (Join-Path $PSScriptRoot 'TIDMonitorHost.exe')).Hash -or
                (Get-FileHash (Join-Path $agentDir 'windows-monitor-agent.ps1')).Hash -ne (Get-FileHash (Join-Path $PSScriptRoot 'windows-monitor-agent.ps1')).Hash -or
                (Get-FileHash (Join-Path $agentDir 'NanoKVM-DisplayTopology.ps1')).Hash -ne (Get-FileHash (Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1')).Hash -or
                (Get-FileHash (Join-Path $agentDir 'MonitorInventory.ps1')).Hash -ne (Get-FileHash (Join-Path $PSScriptRoot 'MonitorInventory.ps1')).Hash) {
                $script:step='AGENT'
                Signal 'AGENT'
                try {
                    & (Join-Path $PSScriptRoot 'Install-WindowsPortable.ps1') -Upgrade -HostTaskUpdate -VerifyBinding:$restoreBinding
                } catch {
                    if ($_.Exception.Message -cmatch '^TID_TASK_(UPDATE|START|STOP|COPY|CANCEL|RESTORE|BINDING|CODE3[1-7])$') {
                        $script:step='TASK'+$Matches[1]
                    }
                    throw
                }
            } elseif ((Get-ScheduledTask -TaskName $monitorTask).State -ne 'Running') {
                Start-ScheduledTask -TaskName $monitorTask
            }
        }
        $script:step='LINK'
        Signal 'LINK'
        Wait-Host ($selected.Count -gt 0)
        if ($hdmi.Count) {
            $script:step='MIRROR'
            Signal 'DISPLAY'
            . (Join-Path $PSScriptRoot 'MonitorInventory.ps1')
            for($i=0;$i -lt 24;$i++){
                $live=[NanoKvmDisplayLayout]::Read()
                $targets=@([NanoKvmDisplayLayout]::Screens($live))
                $prefPath=Join-Path $agentDir 'hdmi-output.txt'
                $outPath=if ([IO.File]::Exists($prefPath)) {[IO.File]::ReadAllText($prefPath).Trim()}else{''}
                $snapshot=Get-NanoKvmInventory $live $targets ([Windows.Forms.Screen]::AllScreens) $outPath -Physical
                if (!$mirror -and $snapshot.Reason -eq 'ready') {break}
                if ($mirror -and @($snapshot.Entries|Where-Object {!$_.Hdmi -and $_.Mirrored -and (Get-TidDisplayId $_.Identity) -in $screenIds}).Count -eq 1) {break}
                Start-Sleep -Milliseconds 500
            }
            if ($i -ge 24) {throw 'Display change not confirmed'}
            # Repair only a previously opted-in logon mirror on this exact HDMI
            # output. Never persist a remote selection of a secondary monitor.
            $displayRoot=Split-Path -Parent $agentDir
            $loginOutput=Join-Path $displayRoot 'startup-hdmi.txt'
            if ($mirror -and [IO.File]::Exists($loginOutput)) {
                $markedPath=[IO.File]::ReadAllText($loginOutput).Trim()
                $clone=Get-KvmVerifiedClone $targets $outPath
                if ($clone -and $clone.Output -eq $markedPath -and
                    @($targets|Where-Object {$_.DevicePath -eq $markedPath -and $_.IsPrimary}).Count -eq 1) {
                    if (!('TidConsole' -as [type])) {
                        Add-Type -Path (Join-Path $PSScriptRoot 'NanoKVM-Projector.cs') -ReferencedAssemblies System.Windows.Forms.dll,System.Drawing.dll
                    }
                    $null=Save-TidStartupClone $displayRoot $markedPath
                }
            }
        }
        Signal 'APPLIED'
    } catch {
        if ($modified -and $bridge) {
            if ($hadChoice) {[IO.File]::Copy((Join-Path $backup 'monitors.json'),$screenPath,$true)}
            else {[IO.File]::Delete($screenPath)}
        }
        if ($restart) {
            $script:step='ROLLBACK'
            Stop-Controller $worker
            [IO.File]::Copy((Join-Path $backup 'profile.dpapi'),$path,$true)
            [IO.File]::Copy((Join-Path $backup 'Start-PortableKVM.ps1'),$startFile,$true)
            $null=Launch-Controller
            $script:step='RESTORED'
        }
        throw
    }
}

try {
    . (Join-Path $source 'PortableKVM.Mount.ps1')
    $step='USER'
    Assert-KvmOrdinaryUser
    $step='USB'
    $ips=[IO.File]::ReadAllLines((Join-Path $PSScriptRoot 'usb.txt'))
    $link=[pscustomobject]@{usb_host_ipv4=$ips[0];usb_kvm_ipv4=$ips[1]}
    $adapter=Get-KvmUsbAdapter $link
    if (!$adapter) {throw 'USB'}
    $link|Add-Member -NotePropertyName usb_interface_guid -NotePropertyValue ([string]$adapter.InterfaceGuid)
    $step='PROFILE'
    $cert=[IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'server.der'))
    $public=[Convert]::ToBase64String($cert)
    $profile=$null
    if ([IO.File]::Exists($path)) { $profile=Read-KvmProtectedJson $path }
    if ($profile) {
        if (@($profile.devices).Count -ne 1) {throw 'Multiple profiles'}
        $device=@($profile.devices)[0]
        $priorLink=Get-KvmUsbLink $device
        if (!$priorLink -or $priorLink.usb_host_ipv4 -ne $ips[0] -or $priorLink.usb_kvm_ipv4 -ne $ips[1] -or
            !(Get-KvmUsbAdapter $priorLink)) {throw 'Different USB device'}
        $paired=!!(Get-KvmProperty (Get-KvmProperty $device 's3') 'usb_id')
        if ($paired -and $device.usb_drive.certificate -cne $public) {throw 'Different certificate'}
        $bridge=!!(Get-KvmProperty $device 'host')
        $export=$bridge -and @($device.host.roots).Count -gt 0
        $saved=Read-CurrentStatus
        if ($paired -and (Test-ReadableDrive $saved $profile.drive $export) -and $Action -in @('Check','Connect')) {
            $step='VERIFY'
            Wait-Drive $profile.drive $export $saved.supervisor.pid
            return
        }
        if ($Action -eq 'Check') { Signal 'KNOWN'; return }
        if ($Action -eq 'Connect' -and $paired) {
            $step='VERIFY'
            if (!$saved) { $null=Launch-Controller }
            Wait-Drive $profile.drive $export
            return
        }
    } elseif ($Action -eq 'Check') { Signal 'NEW'; return }
    $dependencies=[pscustomobject]@{
        rclone=@{url='https://downloads.rclone.org/v1.76.0/rclone-v1.76.0-windows-amd64.zip';version='1.76.0';sha256='8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'}
        winfsp=@{url='https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi';sha256='36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'}
    }
    if ($Action -in @('Inventory','Apply')) { Set-Resources; return }
    if ($profile -and $bridge -and !(Get-KvmProperty $device 's3')) {
        $device|Add-Member -NotePropertyName usb_drive -NotePropertyValue ([pscustomobject]@{certificate=$public;region='us-east-1'}) -Force
        $device|Add-Member -NotePropertyName dependencies -NotePropertyValue $dependencies -Force
        Signal 'PAIR'
        $step='PAIR'
        Connect-KvmUsbDrive $device $showCode
        $step='INSTALL'
        Signal 'INSTALL'
        $tempBundle=Join-Path $PSScriptRoot 'Windows-connection.json'
        Write-KvmJson $tempBundle $device
        & (Join-Path $source 'Install-PortableKVM.ps1') -BundlePath $tempBundle -NoStart
        $worker=Launch-Controller
        Wait-Drive (Read-KvmProtectedJson $path).drive $export $worker.Id
        return
    }
    if (!$profile) {
        $device=[pscustomobject]@{schema=1;label='Portable KVM';device_id=(Get-KvmStableId $public);dependencies=$dependencies
            usb_drive=@{link=$link;certificate=$public;region='us-east-1'}}
        $step='PAIR'
        Signal 'PAIR'
        Connect-KvmUsbDrive $device $showCode
        $step='INSTALL'
        Signal 'INSTALL'
        & (Join-Path $source 'Install-PortableKVM.ps1') -UsbDiskProfile $device -NoStart
        $step='VERIFY'
        $worker=Launch-Controller
        Wait-Drive (Read-KvmProtectedJson $path).drive $false $worker.Id
        return
    }
    # Existing direct drive: keep the original bridge, monitor agent and roots.
    if (!$bridge -or !$saved -or !$saved.mount -or $saved.mount.mode -ne 'direct' -or
        $profile.drive -cnotmatch '^[A-Z]:$') {throw 'Unsupported profile'}
    $controller=Get-KvmOwnedProcess $saved.supervisor
    if (!$controller) {throw 'No controller'}
    Signal 'PAIR'
    $step='idle'
    if (!(Test-KvmMountIdle $profile $saved.mount.process)) { throw 'busy' }
    $files=@('PortableKVM.Common.ps1','PortableKVM.Mount.ps1','Start-PortableKVM.ps1')
    $backup=Join-Path $root ('previous\usb-'+[datetime]::UtcNow.ToString('yyyyMMddTHHmmss'))
    Protect-KvmDirectory $backup
    foreach($name in $files) {
        $old=Join-Path $root ('scripts\'+$name)
        $new=Join-Path $source $name
        $errors=$null
        $null=[Management.Automation.Language.Parser]::ParseFile($new,[ref]$null,[ref]$errors)
        if ($errors.Count) {throw 'parse'}
        [IO.File]::Copy($old,(Join-Path $backup $name))
    }
    [IO.File]::Copy($path,(Join-Path $backup 'profile.dpapi'))
    $step='pair'
    $device|Add-Member -NotePropertyName usb_drive -NotePropertyValue ([pscustomobject]@{certificate=[Convert]::ToBase64String($cert);region='us-east-1'}) -Force
    Connect-KvmUsbDrive $device $showCode
    Signal 'INSTALL'
    $step='prepare'
    $plan=Get-KvmMountPlan $profile
    if ($plan.mode -ne 'usb') {throw 'plan'}
    if (!(Test-KvmMountIdle $profile $saved.mount.process)) { throw 'busy' }
    $step='stop'
    Stop-Controller $controller
    $changed=$true
    $step='install'
    $newProcess=$null
    foreach($name in $files) { [IO.File]::Copy((Join-Path $source $name),(Join-Path $root ('scripts\'+$name)),$true) }
    Write-KvmProtectedJson $path $profile
    $newProcess=Launch-Controller
    Wait-Drive $profile.drive $export $newProcess.Id

} catch {
    if ($_.Exception.Message -eq 'USB approval expired.') { $step='EXPIRED' }
    if ($_.Exception.Message -eq 'USB pairing cancelled.') { $step='CANCELLED' }
    if ($changed) {
        try {
            Stop-Controller $newProcess
            foreach($name in $files) { [IO.File]::Copy((Join-Path $backup $name),(Join-Path $root ('scripts\'+$name)),$true) }
            [IO.File]::Copy((Join-Path $backup 'profile.dpapi'),$path,$true)
            $null=Launch-Controller
            $step='RESTORED'
        } catch { $step='ROLLBACK' }
    }
    Signal ('ERROR '+$step.ToUpperInvariant())
    exit 1
}
