[CmdletBinding()]
param([ValidateSet('Choose','Check')][string]$Action='Choose')
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
Add-Type -Path (Join-Path $PSScriptRoot 'NanoKVM-Projector.cs') -ReferencedAssemblies System.Windows.Forms.dll,System.Drawing.dll
& (Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1') -Action List | Out-Null
. (Join-Path $PSScriptRoot 'MonitorInventory.ps1')
$root=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM'
$pin=Join-Path $root 'Monitors\hdmi-output.txt'
$marker=Join-Path $root 'startup-hdmi.txt'
$preferred=if ([IO.File]::Exists($pin)) {[IO.File]::ReadAllText($pin).Trim()} else {''}
function Assert-Desktop {
    if ([TidConsole]::State() -ne 'unlocked') {throw 'Нужен открытый рабочий стол на этом ПК.'}
}
function Get-LayoutKey($layout,[bool]$all) {
    return [NanoKvmDisplayLayout]::Geometry($layout,[NanoKvmDisplayLayout]::Screens($layout),$all)
}
function Assert-Layout($layout,[bool]$clone) {
    [NanoKvmDisplayLayout]::RequireSameTargets($active,$layout)
    if ((Get-LayoutKey $layout $false) -cne $physical) {throw 'Изменилось расположение или разрешение мониторов.'}
    if ($clone) {
        if (![NanoKvmDisplayLayout]::MirrorsPrimary([NanoKvmDisplayLayout]::Screens($layout))) {
            throw 'Windows не подтвердила дублирование основного экрана.'
        }
    } else {
        [NanoKvmDisplayLayout]::RequireExtended($layout)
        if ((Get-LayoutKey $layout $true) -cne $original) {throw 'Изменилась раскладка рабочего стола.'}
    }
}
Assert-Desktop
$active=[NanoKvmDisplayLayout]::Read()
$screens=[NanoKvmDisplayLayout]::Screens($active)
$matchesKvm=@(Resolve-KvmOutput $screens $preferred)
if ($matchesKvm.Count -ne 1 -or !$matchesKvm[0].DevicePath -or
    @($screens | Where-Object {$_.IsNanoKvm -and $_.DevicePath -ne $matchesKvm[0].DevicePath}).Count) {
    throw 'Проверьте выбор выхода в Choose-HDMI.cmd.'
}
$outputPath=$matchesKvm[0].DevicePath
[NanoKvmDisplayLayout]::VerifiedOutput=$outputPath
[NanoKvmDisplayLayout]::RequireExtended($active)
$original=Get-LayoutKey $active $true
$physical=Get-LayoutKey $active $false
$main=@([NanoKvmDisplayLayout]::Screens($active) | Where-Object {$_.IsPrimary -and !$_.IsNanoKvm})
if ($main.Count -ne 1) {throw 'Нужен основной физический монитор.'}
$prior=[NanoKvmDisplayLayout]::ReadSaved()
$wasClone=[NanoKvmDisplayLayout]::MirrorsPrimary([NanoKvmDisplayLayout]::Screens($prior))
Assert-Layout $prior $wasClone
$wasMarked=[IO.File]::Exists($marker)
if ($wasMarked -and [IO.File]::ReadAllText($marker).Trim() -ne $outputPath) {throw 'Сохранён другой выход HDMI.'}
if ($Action -eq 'Check') {
    [pscustomobject]@{Primary=$main[0].Name;SavedMirror=$wasClone;Managed=$wasMarked}
    return
}
foreach ($file in 'windows-monitor-agent.ps1','NanoKVM-DisplayTopology.ps1') {
    $installed=Join-Path $root "Monitors\$file"
    if (![IO.File]::Exists($installed) -or
        (Get-FileHash -LiteralPath $installed).Hash -ne (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file)).Hash) {
        throw 'Сначала обновите Portable KVM через Setup.cmd из этого же комплекта.'
    }
}
if ($wasClone -ne $wasMarked) {throw 'Сохранённая конфигурация не соответствует настройке TID. Изменения отменены.'}
$question=if ($wasClone) {'Вернуть расширение при запуске Windows?'} else {
    "Дублировать основной экран $($main[0].Name) на HDMI при запуске Windows? Во время проверки изображение может кратко исчезнуть."
}
if ([Windows.Forms.MessageBox]::Show($question,'TID   /   HDMI','YesNo','Question','Button2') -ne 'Yes') {return}
$enable=!$wasClone
$target=if ($enable) {[NanoKvmDisplayLayout]::Duplicate($active,$main[0].DevicePath)} else {$active}
$created=$false
$mutex=[Threading.Mutex]::new($false,'Local\TID-Startup-Display',[ref]$created)
if (!$created) {$mutex.Dispose(); throw 'Уже идёт проверка HDMI.'}
$applied=$false
$saved=$false
try {
    Assert-Desktop
    Assert-Layout ([NanoKvmDisplayLayout]::Read()) $false
    Assert-Layout ([NanoKvmDisplayLayout]::ReadSaved()) $wasClone
    [NanoKvmDisplayLayout]::Set($target,$true)
    if ($enable) {
        [NanoKvmDisplayLayout]::Set($target,$false)
        $applied=$true
        $target=[NanoKvmDisplayLayout]::Read()
        Assert-Layout $target $true
    }
    Assert-Desktop
    [NanoKvmDisplayLayout]::Save($target)
    $saved=$true
    Assert-Layout ([NanoKvmDisplayLayout]::ReadSaved()) $enable
    Assert-Layout ([NanoKvmDisplayLayout]::Read()) $enable
    if ($enable) {[NanoKvmDisplayLayout]::Set($active,$false)}
    Assert-Layout ([NanoKvmDisplayLayout]::Read()) $false
    Assert-Layout ([NanoKvmDisplayLayout]::ReadSaved()) $enable
    if ($enable) {[IO.File]::WriteAllText($marker,$outputPath)} else {[IO.File]::Delete($marker)}
} catch {
    $problem=$_
    if ($applied -or $saved) {
        [NanoKvmDisplayLayout]::RequireSameTargets($active,[NanoKvmDisplayLayout]::Read())
        if ($saved) {
            $restore=if ($wasClone) {[NanoKvmDisplayLayout]::Duplicate($active,$main[0].DevicePath)} else {$active}
            [NanoKvmDisplayLayout]::Save($restore)
        }
        [NanoKvmDisplayLayout]::Set($active,$false)
        Assert-Layout ([NanoKvmDisplayLayout]::Read()) $false
        Assert-Layout ([NanoKvmDisplayLayout]::ReadSaved()) $wasClone
    }
    throw $problem
} finally {
    $mutex.Dispose()
    [NanoKvmDisplayLayout]::VerifiedOutput=$null
}
$note=if ($enable) {'Дублирование сохранено. Проверьте HDMI при следующей загрузке Windows.'} else {'Расширение восстановлено.'}
[void][Windows.Forms.MessageBox]::Show($note,'TID   /   HDMI')
