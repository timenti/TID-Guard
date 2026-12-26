[CmdletBinding(DefaultParameterSetName='New')]
param(
    [Parameter(Mandatory, ParameterSetName='New')][string]$TokenFile,
    [Parameter(Mandatory, ParameterSetName='Upgrade')][switch]$Upgrade,
    [Parameter(ParameterSetName='Upgrade')][switch]$HostTaskUpdate,
    [Parameter(ParameterSetName='New')][string]$OutputDevicePath
)

$ErrorActionPreference = 'Stop'
$directory = Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\Monitors'
$task = 'Timenti NanoKVM Monitor Capture'
$rule = 'Timenti-NanoKVM-Monitor-USB'
$agent = 'windows-monitor-agent.ps1'
$files = @($agent,'NanoKVM-Projector.cs','NanoKVM-DisplayTopology.ps1','MonitorInventory.ps1')
$clientIp = '__USB_WINDOWS__'
$deviceIp = '__USB_KVM__'
$port = 8765
$url = "http://${clientIp}:${port}/"

function New-TidMonitorAction {
    # Use the same Windows PowerShell runtime as the legacy task. A GUI parent
    # prevents creation of a console. Closing it also stops its child process.
    $launcher = Join-Path $directory 'TIDMonitorHost.exe'
    if (!(Test-Path -LiteralPath $launcher -PathType Leaf)) {
        $source = @'
using System;
using System.IO;
using System.Diagnostics;
using System.Runtime.InteropServices;
public static class TidMonitorHost {
    [StructLayout(LayoutKind.Sequential)]
    struct Limits {
        public long userTime, jobTime;
        public uint flags;
        public UIntPtr minSet, maxSet;
        public uint processLimit;
        public UIntPtr affinity;
        public uint priority, scheduling;
        public ulong read, write, other, readBytes, writeBytes, otherBytes;
        public UIntPtr processMemory, jobMemory, peakProcess, peakJob;
    }
    [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int type, ref Limits data, int length);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    public static int Main() {
        try {
            var job = CreateJobObject(IntPtr.Zero, null);
            var limits = new Limits { flags = 0x2000 }; // KILL_ON_JOB_CLOSE
            if (job == IntPtr.Zero || !SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(typeof(Limits))) ||
                !AssignProcessToJobObject(job, Process.GetCurrentProcess().Handle)) return 21;
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string engine = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            string runner = Path.Combine(root, "Start-MonitorAgent.ps1");
            var start = new ProcessStartInfo(engine, "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File \"" + runner + "\"") {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true
            };
            using (var child = Process.Start(start)) {
                child.WaitForExit();
                return child.ExitCode;
            }
        } catch (Exception) { return 22; }
    }
}
'@
        Add-Type -TypeDefinition $source -OutputAssembly $launcher -OutputType WindowsApplication
    }
    New-ScheduledTaskAction -Execute $launcher -WorkingDirectory $directory
}

function Wait-Listener([bool]$Running) {
    for ($i=0; $i -lt 30; $i++) {
        $listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        if ([bool]$listener -eq $Running) { return }
        Start-Sleep -Milliseconds 400
    }
    throw "NanoKVM Windows agent listener did not reach running=$Running."
}

foreach ($file in $files) {
    if (!(Test-Path -LiteralPath (Join-Path $PSScriptRoot $file) -PathType Leaf)) { throw "Missing $file" }
}

if ($Upgrade) {
    $previous = (Get-ScheduledTask -TaskName $task).Actions
    $changedAction = $false
    if (!(Test-Path -LiteralPath (Join-Path $directory 'Start-MonitorAgent.ps1') -PathType Leaf)) {
        throw 'The existing interactive Windows agent belongs to another Windows account.'
    }
    $backup = Join-Path $directory ('before-portable-'+[guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($backup)
    foreach ($file in $files) {
        $installed = Join-Path $directory $file
        if (Test-Path -LiteralPath $installed) { Copy-Item -LiteralPath $installed -Destination $backup }
    }
    $action = New-TidMonitorAction
    # Keep a running installation intact if the task cannot be updated.
    $viaHost = $false
    if ($previous[0].Execute -ne $action.Execute) {
        try {
            Set-ScheduledTask -TaskName $task -Action $action -ErrorAction Stop | Out-Null
            $changedAction=$true
        } catch {
            if (!$HostTaskUpdate) { throw 'TID_TASK_UPDATE' }
            [Console]::Out.WriteLine('TID TASK')
            [Console]::Out.Flush()
            $status=[Console]::In.ReadLine()
            if ($status -ceq '36') {throw 'TID_TASK_CANCEL'}
            if ($status -cne '0') {
                if ($status -cmatch '^3[1-7]$') {throw ('TID_TASK_CODE'+$status)}
                throw 'TID_TASK_UPDATE'
            }
            $changedAction=$true
            $viaHost=$true
        }
    }
    $stage='TID_TASK_STOP'
    try {
        Stop-ScheduledTask -TaskName $task
        Wait-Listener $false
        $stage='TID_TASK_COPY'
        foreach ($file in $files) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $directory -Force }
        $stage='TID_TASK_START'
        Start-ScheduledTask -TaskName $task
        Wait-Listener $true
    } catch {
        Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        if ($viaHost) {
            [Console]::Out.WriteLine('TID RESTORETASK')
            [Console]::Out.Flush()
            if ([Console]::In.ReadLine() -cne '0') { $stage='TID_TASK_RESTORE' }
        } elseif ($changedAction) { Set-ScheduledTask -TaskName $task -Action $previous | Out-Null }
        foreach ($file in Get-ChildItem -LiteralPath $backup -File) {
            Copy-Item -LiteralPath $file.FullName -Destination $directory -Force
        }
        Start-ScheduledTask -TaskName $task
        Wait-Listener $true
        throw $stage
    }
    Write-Output 'PORTABLE_WINDOWS_AGENT_ACTIVE'
    return
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (!( [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator) )) {
    throw 'Run this once as administrator under the Windows account that will use NanoKVM.'
}
$adapter = Get-NetIPAddress -IPAddress $clientIp -AddressFamily IPv4 -ErrorAction Stop
if (@($adapter).Count -ne 1 -or $adapter.PrefixLength -ne 24) {
    throw 'Connect the NanoKVM USB data cable and enable Virtual Network on the NanoKVM.'
}
if ((Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) -or
    (Get-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue)) {
    throw 'An existing NanoKVM installation was found. Use -Upgrade.'
}
$token = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $TokenFile)).Trim()
if ($token -cnotmatch '^[A-Za-z0-9_-]{32,128}$') { throw 'Invalid pairing token.' }
[void][IO.Directory]::CreateDirectory($directory)
foreach ($file in $files) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $directory }
$token | ConvertTo-SecureString -AsPlainText -Force | ConvertFrom-SecureString |
    Set-Content -LiteralPath (Join-Path $directory 'token.dpapi') -Encoding ASCII
if ($OutputDevicePath) {
    [IO.File]::WriteAllText((Join-Path $directory 'hdmi-output.txt'),$OutputDevicePath)
}
$runner = Join-Path $directory 'Start-MonitorAgent.ps1'
@'
$ErrorActionPreference = 'Stop'
$credential = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'token.dpapi') | ConvertTo-SecureString
$env:NANOKVM_MONITOR_AGENT_TOKEN = [Net.NetworkCredential]::new('', $credential).Password
$output = Join-Path $PSScriptRoot 'hdmi-output.txt'
if (Test-Path -LiteralPath $output) { $env:NANOKVM_OUTPUT_DEVICE_PATH = [IO.File]::ReadAllText($output).Trim() }
& (Join-Path $PSScriptRoot 'windows-monitor-agent.ps1') -ListenAddress __USB_WINDOWS__ -KvmAddress __USB_KVM__
'@ | Set-Content -LiteralPath $runner -Encoding UTF8

$reserved = $false
$ruleAdded = $false
$registered = $false
try {
    & netsh.exe http add urlacl "url=$url" "user=$($identity.Name)" | Out-Null
    if ($LASTEXITCODE) { throw 'Could not reserve the USB-only HTTP address.' }
    $reserved = $true
    New-NetFirewallRule -Name $rule -DisplayName 'NanoKVM Windows agent over USB' -Direction Inbound `
        -InterfaceAlias $adapter.InterfaceAlias -LocalAddress $clientIp -RemoteAddress $deviceIp `
        -Protocol TCP -LocalPort $port -Action Allow | Out-Null
    $ruleAdded = $true
    $action = New-TidMonitorAction
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
    $principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
    $registered = $true
    Start-ScheduledTask -TaskName $task
    Wait-Listener $true
    Write-Output 'PORTABLE_WINDOWS_AGENT_ACTIVE'
} catch {
    if ($registered) {
        Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
    }
    if ($ruleAdded) { Remove-NetFirewallRule -Name $rule -ErrorAction SilentlyContinue }
    if ($reserved) { & netsh.exe http delete urlacl "url=$url" | Out-Null }
    throw
}
