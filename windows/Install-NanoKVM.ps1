[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$BundlePath = (Join-Path $PSScriptRoot 'Windows-connection.json'),
    [string]$MonitorTokenFile = (Join-Path $PSScriptRoot 'monitor-pairing.token'),
    [scriptblock]$ShowCode
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'Remote-Drive.ps1')) {
    Add-Type -AssemblyName System.Windows.Forms
    $hasUsb = Get-NetIPAddress -AddressFamily IPv4 -IPAddress '__USB_WINDOWS__' -ErrorAction SilentlyContinue
    $default = if ($hasUsb) { 'Button2' } else { 'Button1' }
    $choice = [Windows.Forms.MessageBox]::Show("Да — подключить удалённый диск в Проводнике.`nНет — настроить этот ПК по USB (мониторы и файлы).", 'TID Guard', 'YesNoCancel', 'Question', $default)
    if ($choice -eq 'Cancel') { return }
    if ($choice -eq 'Yes') { & (Join-Path $PSScriptRoot 'Remote-Drive.ps1') -Install; return }
}
$storage = Join-Path $PSScriptRoot 'Storage'
. (Join-Path $storage 'PortableKVM.Common.ps1')
Assert-KvmOrdinaryUser
$root = Get-KvmRoot
$taskName = 'Timenti NanoKVM Monitor Capture'
function Wait-PortableReady {
    $statusPath = Join-Path $root 'runtime\status.json'
    for ($i=0; $i -lt 30; $i++) {
        try {
            $state = Read-KvmJson $statusPath
            $hostUp = @($state.hosts | Where-Object {
                $_.status -eq 'running' -and (Get-KvmOwnedProcess $_.process)
            }).Count -gt 0
            $age = [DateTime]::UtcNow - (Get-Item -LiteralPath $statusPath).LastWriteTimeUtc
            if ($hostUp -and $age.TotalSeconds -lt 15 -and (
                $state.phase -eq 'host-only' -or ($state.mount.status -eq 'mounted' -and (Get-KvmOwnedProcess $state.mount.process))) -and
                (Get-KvmOwnedProcess $state.supervisor) -and
                (Get-ScheduledTask -TaskName $taskName).State -eq 'Running' -and
                (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) { return }
        } catch { Write-Verbose 'Waiting for updated local connector status.' }
        Start-Sleep -Seconds 1
    }
    throw 'Не удалось подтвердить работу дисков и мониторов. Проверьте сеть USB, автозагрузку и запрос перезагрузки WinFsp.'
}
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
$start = Join-Path $root 'scripts\Start-PortableKVM.ps1'
$paired = $task -and (Test-Path -LiteralPath $start -PathType Leaf) -and
    (Test-Path -LiteralPath (Join-Path $root 'profile.dpapi') -PathType Leaf) -and
    (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors\token.dpapi') -PathType Leaf)
if ($paired -and !(Test-Path -LiteralPath $BundlePath -PathType Leaf)) {
    if (!$PSCmdlet.ShouldProcess($env:COMPUTERNAME, 'Подключить ранее разрешённые диски и мониторы')) { return }
    if ($task.State -eq 'Disabled') { throw 'Запуск мониторов отключён в планировщике Windows.' }
    if (Test-Path -LiteralPath (Join-Path $root 'runtime\stop.request')) { throw 'Сейчас выполняется остановка Storage.' }
    $agentDir=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
    $upgrade=$false
    foreach($part in 'MonitorInventory.ps1','NanoKVM-DisplayTopology.ps1','windows-monitor-agent.ps1','NanoKVM-Projector.cs') {
        $installed=Join-Path $agentDir $part
        if (!(Test-Path -LiteralPath $installed) -or
            (Get-FileHash -LiteralPath $installed).Hash -ne (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $part)).Hash) {$upgrade=$true}
    }
    if ($upgrade) { & (Join-Path $PSScriptRoot 'Install-WindowsPortable.ps1') -Upgrade }
    elseif ($task.State -ne 'Running') { Start-ScheduledTask -TaskName $taskName }
    $null = Start-KvmProcess (Join-Path $PSHOME 'powershell.exe') @('-NoProfile','-ExecutionPolicy','RemoteSigned','-File',$start)
    Wait-PortableReady
    & (Join-Path $PSScriptRoot 'Choose-HDMI.ps1') -OnlyIfNeeded
    Write-Host 'Существующее подключение Windows работает.'
    return
}
if (!(Test-Path -LiteralPath $BundlePath -PathType Leaf)) {
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object Windows.Forms.OpenFileDialog
    try {
        $dialog.Title = 'Выберите файл подключения Windows с вашей NanoKVM'
        $dialog.Filter = 'NanoKVM (*.json)|*.json'
        if ($dialog.ShowDialog() -ne 'OK') { throw 'Установка отменена.' }
        $BundlePath = $dialog.FileName
    } finally { $dialog.Dispose() }
    $MonitorTokenFile = Join-Path (Split-Path -Parent $BundlePath) 'monitor-pairing.token'
}
$bundle = Read-KvmJson $BundlePath
Assert-KvmBundle $bundle
$usb = Get-KvmProperty $bundle 'host'
if (!$usb -or $usb.usb_host_ipv4 -ne '__USB_WINDOWS__' -or $usb.usb_kvm_ipv4 -ne '__USB_KVM__') {
    throw 'Нужен профиль с USB-доступом к дискам для этой NanoKVM.'
}
if (!(Get-KvmUsbAdapter $usb)) { throw 'Подключите USB-HID и включите виртуальную сеть NanoKVM.' }
if (!$task -and (!(Test-Path -LiteralPath $MonitorTokenFile -PathType Leaf) -or
    [IO.File]::ReadAllText($MonitorTokenFile).Trim() -cnotmatch '^[A-Za-z0-9_-]{32,128}$')) {
    throw 'Рядом с профилем нужен файл monitor-pairing.token этой NanoKVM.'
}
if (!$PSCmdlet.ShouldProcess($env:COMPUTERNAME, 'Настроить выбранные диски и мониторы NanoKVM')) { return }
& (Join-Path $storage 'Install-PortableKVM.ps1') -BundlePath $BundlePath -WithMonitors -MonitorTokenFile $MonitorTokenFile -ShowCode $ShowCode
if (!(Test-Path -LiteralPath (Join-Path (Get-KvmRoot) 'profile.dpapi'))) { throw 'Профиль Storage не установлен.' }
Wait-PortableReady
& (Join-Path $PSScriptRoot 'Choose-HDMI.ps1') -OnlyIfNeeded
Write-Host 'Службы мониторов и файлов запущены. Проверьте подключение в панели NanoKVM.'
