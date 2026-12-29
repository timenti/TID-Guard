param([Parameter(Mandatory)][string]$Build,[string]$Preview,[switch]$WorkerOnly)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing,System.IO.Compression.FileSystem
$assembly=[Reflection.Assembly]::LoadFile($Build)
$names=$assembly.GetManifestResourceNames()
if ($names -match 'pairing|\.json|\.pfx|\.dpapi|\.token|Remote-Drive') {throw 'Unexpected resource'}
$t=$assembly.GetType('TIDHost',$true)
if ($assembly.GetType('TIDDrive')) {throw 'Unexpected remote client'}
# A short-lived setup process leaves a background controller with its pipes.
# Exercise the compiled worker, including disposal, without touching any drives.
$readSetup=$t.GetMethod('ReadSetup',[Reflection.BindingFlags]'Static,NonPublic')
foreach($sample in @(
    @{signal='READY K:';code=0;expected='READY K:'},
    @{signal='ERROR RESTORED';code=1;expected='ERROR RESTORED'},
    @{signal='READY K:';code=1;expected='ERROR SETUP'},
    @{signal='';code=1;expected='ERROR SETUP'}
)){
    $scriptBlock={
        $i=[Diagnostics.ProcessStartInfo]::new('powershell.exe','-NoProfile -Command Start-Sleep -Seconds 9')
        $i.CreateNoWindow=$true
        $i.UseShellExecute=$false
        $null=[Diagnostics.Process]::Start($i)
        [Console]::WriteLine('TID VERIFY')
    }
    $program=$scriptBlock.ToString()
    if($sample.signal){$program+="`n[Console]::WriteLine('TID "+$sample.signal+"')"}
    $program+="`nexit "+$sample.code
    $proc=[Diagnostics.Process]::new()
    $info=$proc.StartInfo
    $info.FileName='powershell.exe'
    $info.Arguments='-NoProfile -EncodedCommand '+[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($program))
    $info.CreateNoWindow=$true
    $info.UseShellExecute=$false
    $info.RedirectStandardInput=$info.RedirectStandardOutput=$info.RedirectStandardError=$true
    $events=[Collections.Generic.List[string]]::new()
    $onProgress=[Action[string]]{param($v) $events.Add($v)}
    $timer=[Diagnostics.Stopwatch]::StartNew()
    try{$result=$readSetup.Invoke($null,@($proc,$onProgress))}finally{$proc.Dispose()}
    if ($result -cne $sample.expected -or ($events -join ',') -cne 'VERIFY' -or $timer.ElapsedMilliseconds -gt 6500){
        throw "Unexpected setup completion $result after $($timer.ElapsedMilliseconds) ms"
    }
    "Controller pipe test $result in $($timer.ElapsedMilliseconds) ms"
}
if ($WorkerOnly) { return }
$dir=Join-Path $env:TEMP ('tid-host-test-'+[guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($dir)|Out-Null
$flags=[Reflection.BindingFlags]'Instance,NonPublic'
function Member($name) {return $t.GetField($name,$flags).GetValue($ui)}
function Invoke-HostUI($name,$value){$t.GetMethod($name,$flags).Invoke($ui,@($value.psobject.BaseObject))}
try {
    $t.GetMethod('Prepare',[Reflection.BindingFlags]'Static,NonPublic').Invoke($null,@([string]$dir,$true))
    $files=Get-ChildItem -LiteralPath $dir -File -Recurse
    foreach($f in $files | Where-Object Extension -eq '.ps1'){
        $errors=$null
        $null=[Management.Automation.Language.Parser]::ParseFile($f.FullName,[ref]$null,[ref]$errors)
        if ($errors) {throw ($f.Name+': '+$errors[0].Message)}
        if ([IO.File]::ReadAllText($f.FullName) -match '__USB_(KVM|WINDOWS)__') { throw 'Unbound USB network' }
    }
    foreach($pkg in $files|Where-Object Extension -in '.msi','.zip'){
        if ($pkg.BaseName.Split('-')[-1] -ne (Get-FileHash $pkg.FullName).Hash.Substring(0,16)) {throw 'Incorrect offline package'}
    }
    $cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new((Join-Path $dir 'server.der'))
    if ($cert.HasPrivateKey) { throw 'Unexpected private key' }
    # Test the actual embedded script even on a build PC without an HDMI KVM.
    & {
        . (Join-Path $dir 'Storage\PortableKVM.Common.ps1')
        . (Join-Path $dir 'MonitorInventory.ps1')
        $displays=@(foreach($i in 0..2){
            [pscustomobject]@{IsNanoKvm=($i -eq 2);DevicePath="display$i";DesktopSource=$i;Name=@('Left','Right','HDMI')[$i]}
        })
        $layout=@{
            Paths=@(foreach($i in 0..2){@{source=@{mode=$i}}})
            Modes=@(foreach($i in 0..2){@{type=1;sourceWidth=1920;sourceHeight=1080;sourceX=$i*1920;sourceY=0}})
        }
        $result=Get-NanoKvmInventory $layout $displays @() 'display2'
        if ($result.Reason -ne 'ready' -or ($result.Entries.Name -join ',') -ne 'Left,Right,HDMI') {throw 'Extended HDMI'}
        $filtered=Select-TidDisplays $result @{monitors=@(Get-TidDisplayId 'display1')}
        if (($filtered.Entries.Name -join ',') -ne 'Right,HDMI' -or $filtered.Entries[1].Id -ne 2){throw 'Monitor selection'}
        $displays[2].DesktopSource=0
        $clone=Get-NanoKvmInventory $layout $displays @() 'display2'
        if ($clone.Reason -ne 'hdmi_duplicated' -or $clone.Entries[0].Name -ne 'Left'){throw 'Cloned HDMI'}
        $layout.Paths[2].source.mode=0
        $layout.Modes[0].sourceX=-1080
        $layout.Modes[0].sourceY=-441
        foreach ($turn in 2,4,3,1) {
            foreach ($i in 0,2) { $layout.Paths[$i].target=@{rotation=$turn} }
            $portrait=(Get-NanoKvmInventory $layout $displays @() 'display2' -Physical).Entries[0]
            $width=if ($turn -in 2,4) {1080} else {1920}
            if (!$portrait.Mirrored -or $portrait.Rotation -ne 90*($turn-1) -or $portrait.Bounds.Width -ne $width -or
                $portrait.Bounds.X -ne -1080 -or $portrait.Bounds.Y -ne -441) {throw 'Rotated desktop mapping'}
        }
        $single=Get-NanoKvmInventory $layout @($displays[2]) @() 'display2'
        if ($single.Entries.Count -ne 1 -or $single.Entries[0].Name -ne 'HDMI'){throw 'HDMI only'}
    }
    # Check only. Run against an isolated empty profile and a simulated USB NIC.
    # No Windows installation, driver, network connection or real device.
    $probe=Join-Path $dir 'probe.ps1'
    [IO.File]::WriteAllText($probe,@'
$env:LOCALAPPDATA=$PSScriptRoot
function Get-NetIPAddress {param($AddressFamily,$IPAddress,$ErrorAction) [pscustomobject]@{InterfaceIndex=201}}
function Get-NetAdapter {param($InterfaceIndex,$ErrorAction) [pscustomobject]@{Status='Up';InterfaceGuid=[guid]::Empty;InterfaceDescription='USB Ethernet'}}
function Get-CimInstance {param($ClassName,$Filter,$ErrorAction)
 if($ClassName -eq 'Win32_LogicalDisk'){
 [pscustomobject]@{DeviceID='C:';VolumeSerialNumber='12345678';VolumeName='Local';Size=100GB;FreeSpace=10GB}
 [pscustomobject]@{DeviceID='E:';VolumeSerialNumber='55667788';VolumeName='TID_HOST';Size=80MB;FreeSpace=20MB}
 }else{[pscustomobject]@{PNPDeviceID='USB\TEST'}}}
& (Join-Path $PSScriptRoot 'Host-Setup.ps1') -Action Check
'@)
    $preflight=& "$PSHOME\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File $probe
    if ($preflight -eq 'TID ERROR USER') {Write-Output 'Preflight refused elevation as expected'}
    elseif ($LASTEXITCODE -or $preflight -cne 'TID NEW') {throw "Unexpected preflight: $preflight"}
    if(Test-Path (Join-Path $dir 'PortableKVM')){throw 'Status check created a profile'}
    if($preflight -eq 'TID NEW'){
        [IO.File]::WriteAllText($probe,[IO.File]::ReadAllText($probe).Replace('-Action Check','-Action Inventory'))
        $result=& "$PSHOME\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File $probe
        if ($result -notmatch '^TID ITEMS '){throw "No inventory: $result"}
        $catalog=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($result.Substring(10))) | ConvertFrom-Json
        if ($catalog.paired -or @($catalog.rows | Where-Object id -like 'd*').Count -ne 1){throw 'Disk filtering failed'}
    }
    foreach($dpi in 96,144,192){
        $ui=[Activator]::CreateInstance($t)
        try{
            Invoke-HostUI 'ResizeDpi' $dpi
            $ui.CreateControl()
            foreach ($state in 'NEW','CODE 324816','INSTALL','AGENT','LINK','DISPLAY','ERROR TASKUPDATE','ERROR TASKSTOP','ERROR TASKCOPY','ERROR TASKSTART','ERROR LINK','READY K:','ERROR EXPIRED','ERROR USB'){
                $t.GetField('busy',$flags).SetValue($ui,$false)
                (Member 'main').Visible=$true
                (Member 'close').Visible=$true
                $t.GetMethod('Home',$flags).Invoke($ui,$null)
                $busy=$state -match 'CODE|INSTALL|AGENT|LINK|DISPLAY'
                $t.GetField('busy',$flags).SetValue($ui,[bool]$busy)
                $ui.ClientSize=New-Object Drawing.Size([int](462*$dpi/96),[int](492*$dpi/96))
                Invoke-HostUI 'ShowState' $state
                if ($busy) { (Member 'check').Visible=(Member 'full').Visible=$false }
                $visible=@($ui.Controls|Where-Object {[Windows.Forms.Control].GetMethod('GetState',$flags).Invoke($_,@(2))})
                foreach($item in $visible){
                    if(!$ui.ClientRectangle.Contains($item.Bounds)){throw $item.GetType().Name}
                    if($item.GetType().Name -eq 'ActionKey'){
                        foreach($peer in $visible) {
                            if ($item -ne $peer -and $item.Bounds.IntersectsWith($peer.Bounds)) { throw "Overlapping controls $state" }
                        }
                    }
                }
                if($Preview -and $dpi -eq 96){
                    $image=New-Object Drawing.Bitmap($ui.Width,$ui.Height)
                    try{
                        $ui.DrawToBitmap($image,$ui.ClientRectangle)
                        foreach($item in $visible){
                            $null=$item.Handle
                            $item.DrawToBitmap($image,$item.Bounds)
                        }
                        $image.Save((Join-Path $Preview ($state.Replace(' ','-').Replace(':','')+'.png')),[Drawing.Imaging.ImageFormat]::Png)
                    }finally{$image.Dispose()}
                }
            }
            Add-Type -AssemblyName System.Web.Extensions
            $json=New-Object Web.Script.Serialization.JavaScriptSerializer
            $kind=$assembly.GetType("HostList")
            $mock=@{stamp='ok';paired=$false;rows=@(
                @{id='m1';name='ROG Swift OLED';detail='3840 × 2160';selected=$true},
                @{id='m2';name='Studio Display';detail='2560 × 1440'},
                @{id='m3';name='Отдельный экран NanoKVM Pro';detail='Дополнительный рабочий стол';hdmi=$true;selected=$false},
                @{id='d1';name='Диск C:';detail='230 ГБ свободно из 953 ГБ';selected=$true},
                @{id='d2';name='Диск D:';detail='844 ГБ свободно из 1 862 ГБ'})}
            foreach ($paired in $false,$true){
                $mock.paired=$paired
                $list=$json.Deserialize(($mock|ConvertTo-Json -Depth 6),$kind)
                $t.GetField('busy',$flags).SetValue($ui,$false)
                $t.GetMethod('Home',$flags).Invoke($ui,$null)
                Invoke-HostUI 'ShowChoices' $list
                $panel=Member 'resources'
                if ($panel.Controls.Count -ne 7 -or $panel.Bottom -ge (Member 'check').Top -or
                    (Member 'check').Right -ge (Member 'main').Left -or (Member 'main').Right -gt $ui.ClientSize.Width){throw 'Resource selection bounds'}
                if (!$panel.Controls[1].Checked -or !$panel.Controls[3].AutoCheck){throw 'Incorrect switches'}
                $panel.Controls[1].Checked=$false
                if ((Member 'main').Enabled){throw 'Mirror without a source'}
                $panel.Controls[3].Checked=$true
                if (!(Member 'main').Enabled){throw 'Cannot select independent HDMI'}
                $panel.Controls[1].Checked=$true
                $panel.Controls[3].Checked=$false
                if ($Preview -and $dpi -eq 96 -and !$paired){
                    $image=New-Object Drawing.Bitmap($ui.Width,$ui.Height)
                    try{
                        $ui.DrawToBitmap($image,$ui.ClientRectangle)
                        foreach($item in @($ui.Controls|Where-Object {[Windows.Forms.Control].GetMethod('GetState',$flags).Invoke($_,@(2))})){
                            $null=$item.Handle
                            $item.DrawToBitmap($image,$item.Bounds)
                        }
                        foreach($item in $panel.Controls){
                            $null=$item.Handle
                            $rect=$item.Bounds
                            $rect.Offset($panel.Location)
                            $item.DrawToBitmap($image,$rect)
                        }
                        $image.Save((Join-Path $Preview 'Devices.png'),[Drawing.Imaging.ImageFormat]::Png)
                    }finally{$image.Dispose()}
                }
            }
        }finally{$ui.Dispose()}
    }
    'Host resources, scripts, offline packages, 48 layout states OK'
} finally {
    if((Split-Path $dir -Parent) -eq $env:TEMP -and (Split-Path $dir -Leaf) -match '^tid-host-test-[a-f0-9]{32}$'){ Remove-Item -LiteralPath $dir -Recurse -Force }
}
