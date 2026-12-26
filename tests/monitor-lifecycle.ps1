$ErrorActionPreference='Stop'
# Only the standalone functions below run. No HTTP listener, display or HID.
$errors=$null
$source=Join-Path $PSScriptRoot '..\windows\windows-monitor-agent.ps1'
$tree=[Management.Automation.Language.Parser]::ParseFile($source,[ref]$null,[ref]$errors)
if ($errors) {throw $errors[0]}
foreach ($fn in $tree.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true)) {
    if ($fn.Name -in @('Read-MonitorJson','Invoke-MonitorInput','Initialize-Projection')) {
        . ([scriptblock]::Create($fn.Extent.Text.Replace('[TidConsole]','[FixtureConsole]')))
    }
}
Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
public class PartialUsb : MemoryStream {
    public PartialUsb() : base(new byte[]{123,125}) {}
    public override Task<int> ReadAsync(byte[] b,int o,int c,CancellationToken token) {
        if (Position < Length) return base.ReadAsync(b,o,1,token);
        return Task.Delay(3200).ContinueWith(t => 0);
    }
    public override int Read(byte[] b,int o,int c) {
        if(Position>=Length) Thread.Sleep(3200);
        return base.Read(b,o,Math.Min(1,c));
    }
}
public class NanoMonitorMouse {
    public static int Releases;
    public static int Reports;
    public static bool FailPosition;
    public static string PositionFailure;
    public static void Report(int left,int top,int width,int height,int x,int y,int buttons,int wx,int wy,bool verify) {
        Reports++;
        if(FailPosition) throw new InvalidOperationException("fixture: position denied");
        if(!verify || left!=0 || top!=0 || width!=1920 || height!=1080 || x!=35000 || y!=35000 || buttons!=0 || wx!=0 || wy!=0)
            throw new InvalidOperationException("unexpected cursor parameters");
    }
    public static void Release() { Releases++; }
}
public class FixtureConsole {
    public static string Current="locked";
    public static string State(){return Current;}
}
'@
function Sample($stream,$len) {
    [pscustomobject]@{InputStream=$stream;ContentLength64=$len;ContentType='application/json'}
}
$clock=[Diagnostics.Stopwatch]::StartNew()
$result=Invoke-MonitorInput (Sample ([PartialUsb]::new()) 8)
if ($result -ne 400 -or $clock.ElapsedMilliseconds -gt 1500) {throw "Incomplete USB request held agent for $($clock.ElapsedMilliseconds) ms"}
"Partial USB request rejected in $($clock.ElapsedMilliseconds) ms"
$body=[Text.Encoding]::UTF8.GetBytes('{"release":true}')
if ((Invoke-MonitorInput (Sample ([IO.MemoryStream]::new($body)) $body.Length)) -ne 200 -or [NanoMonitorMouse]::Releases -lt 1) {throw 'Release failed after truncation'}
$body=[Text.Encoding]::UTF8.GetBytes('{"monitor":999,"buttons":1,"x":1,"y":1,"wheelX":0,"wheelY":0}')
if ((Invoke-MonitorInput (Sample ([IO.MemoryStream]::new($body)) $body.Length)) -ne 409) {throw 'Unknown desktop accepted input'}
if ((Invoke-MonitorInput (Sample ([IO.MemoryStream]::new($body)) ($body.Length+1))) -ne 400) {throw 'Unexpected EOF accepted'}
if ((Read-MonitorJson (Sample ([PartialUsb]::new()) 2)).PSObject.Properties.Count -gt 0) {throw 'Unexpected JSON'}
$body=[Text.Encoding]::UTF8.GetBytes('{"monitor":999,"x":35000,"y":35000,"buttons":0,"wheelX":0,"wheelY":0}')
function Test-MirroredRequest {
    Invoke-MonitorInput (Sample ([IO.MemoryStream]::new($body)) $body.Length) $script:replyHeaders $true
}
$script:replyHeaders=@{}
[FixtureConsole]::Current='unlocked'
$script:monitorMode=2
$script:projectionBounds=@{2=[pscustomobject]@{Left=0;Top=0;Width=1920;Height=1080}}
if ((Test-MirroredRequest) -ne 200 -or [NanoMonitorMouse]::Reports -ne 1) {throw 'Mirrored cursor not confirmed'}
[FixtureConsole]::Current='locked'
if ((Test-MirroredRequest) -ne 409 -or [NanoMonitorMouse]::Reports -ne 1) {throw 'Locked cursor moved'}
[FixtureConsole]::Current='unlocked'
$script:monitorMode=3
if ((Test-MirroredRequest) -ne 404 -or [NanoMonitorMouse]::Reports -ne 1) {throw 'Missing geometry used'}
$script:monitorMode=2
[NanoMonitorMouse]::FailPosition=$true
[NanoMonitorMouse]::PositionFailure='position-changed'
if ((Test-MirroredRequest) -ne 503 -or $script:replyHeaders['X-TID-Pointer'] -ne 'position-changed' -or
    [NanoMonitorMouse]::Reports -ne 2) {throw 'Failure classification or replay'}
$script:replyHeaders=@{}
[NanoMonitorMouse]::PositionFailure='private-error'
if ((Test-MirroredRequest) -ne 503 -or $script:replyHeaders.Count -ne 0) {throw 'Unexpected diagnostic details'}
# Reproduce a display-driver error on the first inventory. Load only type
# definitions and use a fake inventory. Never apply a real topology.
$agent=Join-Path $PSScriptRoot '..\windows'
$init=$tree.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Initialize-Projection'},$true)
$initSource=$init.Extent.Text.Replace('$PSScriptRoot','$agent')
if ($PSVersionTable.PSEdition -eq 'Core') {
    # This fixture runs on both Windows PowerShell (production) and pwsh.
    # WinForms and Drawing use forwarded types in separate .NET assemblies.
    $initSource=$initSource.Replace('System.Windows.Forms.dll,System.Drawing.dll','System.Windows.Forms.dll,System.Drawing.dll,System.Drawing.Primitives.dll,System.Drawing.Common.dll,System.Windows.Forms.Primitives.dll,System.ComponentModel.Primitives.dll,System.ComponentModel.dll,System.Threading.Thread.dll,System.Diagnostics.Process.dll,System.Collections.dll,System.Threading.dll,System.Runtime.InteropServices.dll')
}
. ([scriptblock]::Create($initSource))
function Update-ProjectionInventory {throw 'driver enumerating'}
Initialize-Projection
if (!('NanoKvmDisplayLayout' -as [type])) {throw 'Topology assembly missing'}
'Transient inventory failure did not terminate startup'
# Exercise the compiled production mapping and readback with no user32 calls.
$mouse=$tree.Find({param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] -and $n.Value.Contains('class NanoMonitorMouse')},$true).Value
$mouse=$mouse.Replace('class NanoMonitorMouse','class PositionFixture')
$mouse=$mouse.Replace('SetCursorPos(targetX, targetY)','FakeSet(targetX, targetY)')
$mouse=$mouse.Replace('GetSystemMetrics(', 'Metric(').Replace('static extern int Metric(', 'static extern int GetSystemMetrics(')
$mouse=$mouse.Replace('SendInput(1,','FakeInput(1,')
$mouse=$mouse.Replace('if (!GetCursorPos(out actual))','if (!FakeRead(out actual))')
$mouse=$mouse.Replace('static int held;',@'
    static int held;
    static Point sample;
    public static int Mode, Calls, Reads;
    static int Metric(int index) { return new int[]{-1920,-441,3840,1920}[index-76]; }
    static uint FakeInput(uint n,Input[] a,int size) {
        Calls++; Reads=0;
        if(n!=1 || a.Length!=1 || a[0].mouse.flags!=0xC001 || a[0].mouse.data!=0)
            throw new System.Exception("Not a single pure move");
        sample=new Point{x=a[0].mouse.dx*3840/65536-1920,y=a[0].mouse.dy*1920/65536-441};
        return Mode==1?0u:1u;
    }
    static bool FakeSet(int x,int y) {throw new System.Exception("Unexpected positioning fallback");}
    static bool FakeRead(out Point result) { Reads++; result=sample; if(Mode==3 || (Mode==4 && Reads==1)) result.x++; return Mode!=2; }
    public static void CheckAxis(int origin, int size) {
        for(int i=0;i<size;i++)
            if((long)Axis(origin+i,origin,size)*size/65536!=i)throw new System.Exception("Pixel mismatch");
    }
'@)
if ($mouse.Contains('SetCursorPos(target') -or $mouse.Contains('!GetCursorPos(') -or
    $mouse.Contains('SendInput(1,') -or $mouse.Contains('GetSystemMetrics(7')) { throw 'Mock missing' }
Add-Type -TypeDefinition $mouse
if (![PositionFixture]::TestGeometry()) {throw 'Geometry failed'}
foreach ($size in 1080,1920,3000,3840,7680,65536) { [PositionFixture]::CheckAxis(-1080,$size) }
foreach ($mode in 0,1,2,3) {
    [PositionFixture]::Mode=$mode
    $failed=$false
    try { [PositionFixture]::Report(-1920,0,1920,1080,35000,35000,0,0,0,$true) }
    catch { $failed=$true }
    if ($failed -ne ($mode -ne 0) -or [PositionFixture]::Calls -ne $mode+1) {throw 'Position verification failed'}
}
if ([PositionFixture]::PositionFailure -ne 'position-changed') {throw 'Cursor mismatch not detected'}
[PositionFixture]::Mode=4
[PositionFixture]::Report(0,0,1920,1080,35000,35000,0,0,0,$false)
if ([PositionFixture]::PositionFailure -or [PositionFixture]::Reads -ne 2 -or [PositionFixture]::Calls -ne 5) {throw 'Queued move repeated or not verified'}
'Monitor lifecycle OK'
