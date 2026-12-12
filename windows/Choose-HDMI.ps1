[CmdletBinding()]
param([switch]$OnlyIfNeeded)
$ErrorActionPreference='Stop'
$dir=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
if (!(Test-Path -LiteralPath (Join-Path $dir 'MonitorInventory.ps1'))) {throw 'Сначала запустите Setup.cmd.'}
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
& (Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1') -Action List | Out-Null
. (Join-Path $PSScriptRoot 'MonitorInventory.ps1')
$pin=Join-Path $dir 'hdmi-output.txt'
$old=if([IO.File]::Exists($pin)){[IO.File]::ReadAllText($pin).Trim()}else{''}
$layout=[NanoKvmDisplayLayout]::Read()
$screens=@([NanoKvmDisplayLayout]::Screens($layout))
if ($OnlyIfNeeded -and (@(Resolve-KvmOutput $screens $old).Count -eq 1 -or $screens.Count -lt 2)) {return}
function Get-DisplaySignature($items) {
    return (($items|ForEach-Object {$_.DevicePath+'='+$_.DesktopSource}|Sort-Object) -join '|')
}
$signature=Get-DisplaySignature $screens
$form=[Windows.Forms.Form]::new()
$form.Text='NanoKVM   /   HDMI'
$form.ClientSize=[Drawing.Size]::new(500,340)
$form.StartPosition='CenterScreen'
$form.FormBorderStyle='FixedDialog'
$form.MaximizeBox=$false
$form.BackColor=[Drawing.Color]::FromArgb(24,24,26)
$form.ForeColor=[Drawing.Color]::White
$form.Font=[Drawing.Font]::new('Segoe UI',11)
function Add-ChoiceControl($control,$x,$y,$w,$h,$label) {
    $control.SetBounds($x,$y,$w,$h)
    $control.Text=$label
    $form.Controls.Add($control)
}
$heading=[Windows.Forms.Label]::new()
$heading.Font=[Drawing.Font]::new('Segoe UI',15,[Drawing.FontStyle]::Bold)
Add-ChoiceControl $heading 22 17 450 38 'Какой выход подключён к NanoKVM?'
Add-ChoiceControl ([Windows.Forms.Label]::new()) 24 61 450 48 'Сверьте название и расположение в параметрах дисплея Windows. Выбор сохраняется только на этом ПК.'
$list=[Windows.Forms.ListBox]::new()
$list.BackColor=[Drawing.Color]::FromArgb(42,42,45)
$list.ForeColor=[Drawing.Color]::White
$list.BorderStyle='None'
Add-ChoiceControl $list 24 120 452 132 ''
$options=@()
for($i=0;$i -lt $screens.Count;$i++){
    $d=$screens[$i]
    $idx=$layout.Paths[$i].source.mode
    if (!$d.DevicePath -or $idx -ge $layout.Modes.Count) {continue}
    $m=$layout.Modes[$idx]
    if ($m.type -ne 1) {continue}
    $model=if ($d.DevicePath -match 'DISPLAY#([A-Z0-9]{7})#'){$Matches[1]}else{'HDMI'}
    $title=if ($d.Name.Trim()) {$d.Name.Trim()} else {$model}
    $line='{0}    {1} × {2}    ({3}, {4})' -f $title,$m.sourceWidth,$m.sourceHeight,$m.sourceX,$m.sourceY
    [void]$list.Items.Add($line)
    $options+=$d.DevicePath
}
$cancel=[Windows.Forms.Button]::new()
$cancel.DialogResult='Cancel'
$cancel.FlatStyle='Flat'
Add-ChoiceControl $cancel 24 273 140 44 'Отмена'
$form.CancelButton=$cancel
$save=[Windows.Forms.Button]::new()
$save.DialogResult='OK'
$save.Enabled=$false
$save.BackColor=[Drawing.Color]::White
$save.ForeColor=[Drawing.Color]::Black
$save.FlatStyle='Flat'
Add-ChoiceControl $save 214 273 262 44 'Сохранить выбор HDMI'
$list.Add_SelectedIndexChanged({
    $save.Enabled=$list.SelectedIndex -ge 0 -and @($list.Items|Where-Object {$_ -eq $list.SelectedItem}).Count -eq 1
})
try {
    if ($form.ShowDialog() -ne 'OK' -or $list.SelectedIndex -lt 0) {return}
    $chosen=$options[$list.SelectedIndex]
    $fresh=@([NanoKvmDisplayLayout]::Screens([NanoKvmDisplayLayout]::Read()))
    if ((Get-DisplaySignature $fresh) -ne $signature -or @($fresh|Where-Object DevicePath -eq $chosen).Count -ne 1) {
        throw 'Список экранов изменился. Откройте выбор HDMI ещё раз.'
    }
    $temp=$pin+'.'+[guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllText($temp,$chosen)
        if ([IO.File]::Exists($pin)) {[IO.File]::Replace($temp,$pin,($temp+'.bak'))}
        else {[IO.File]::Move($temp,$pin)}
    } finally {if ([IO.File]::Exists($temp)) {[IO.File]::Delete($temp)}}
} finally {$form.Dispose()}
