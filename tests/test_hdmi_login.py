"""Run the Windows HDMI setup against an in-memory display driver only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


DRIVER = r"""
    static void Check(int error,string stage) {
        if(error!=0) throw new Win32Exception(error,stage);
    }
    static string SourceKey(Source s) { return s.id.ToString(); }
    static bool SameAdapter(Luid a,Luid b) { return a.low==b.low; }
    const uint SaveToDatabase=512;
    public static string Fault="";
    public static int Saves;
    static Layout NewLayout() {
        var d=new Layout{Paths=new DisplayPath[3],Modes=new Mode[3]};
        for(uint i=0;i<3;i++){
            d.Paths[i].source.id=i;
            d.Paths[i].source.mode=i;
            d.Paths[i].target.id=i;
            d.Paths[i].target.rotation=i==1 ? 2 : 1;
            d.Modes[i].type=1;
            d.Modes[i].sourceWidth=1920;
            d.Modes[i].sourceHeight=1080;
            d.Modes[i].sourceX=(int)i*1920;
        }
        return d;
    }
    static Layout active=NewLayout(), saved=NewLayout();
    public static Layout Read(){return active;}
    public static Layout ReadSaved(){return saved;}
    public static void Boot(){active=saved;}
    static Layout ReadPaths(uint flags){return NewLayout();}
    static int DisplayConfigGetDeviceInfo(ref TargetName info) {
        info.devicePath="output"+info.header.id;
        info.friendly=new[]{"LG","Samsung","NanoKVM"}[info.header.id];
        return 0;
    }
    static int SetDisplayConfig(uint n,DisplayPath[] p,uint count,Mode[] m,uint flags) {
        if((flags&Validate)!=0) return Fault=="reject"?87:0;
        if((flags&Apply)==0 || (flags&Supplied)==0) return 87;
        var d=new Layout{Paths=(DisplayPath[])p.Clone(),Modes=(Mode[])m.Clone()};
        if(d.Paths[2].source.mode==NoMode) d.Paths[2].source.mode=2;
        bool clone=d.Paths[2].source.id==0;
        if((flags&SaveToDatabase)!=0) {
            if(Fault=="save") return 87;
            Saves++;
            saved=d;
            if(Fault=="wrong-saved" && clone) saved=NewLayout();
        } else if(clone && Fault=="wrong") d.Paths[2].source=d.Paths[1].source;
        else if(clone && Fault=="move") d.Modes[1].sourceX++;
        else if(!clone && Fault=="shift-hdmi") d.Modes[d.Paths[2].source.mode].sourceX++;
        else if(!clone && Fault=="shift-physical") d.Modes[1].sourceX++;
        active=d;
        return 0;
    }
"""

RUN = r"""
$ErrorActionPreference='Stop'
$env:LOCALAPPDATA=$PSScriptRoot
& "$PSScriptRoot\NanoKVM-DisplayTopology.ps1" -Action List | Out-Null
function Check-State($saved,$live) {
    $db=[NanoKvmDisplayLayout]::ReadSaved()
    $cur=[NanoKvmDisplayLayout]::Read()
    if ([NanoKvmDisplayLayout]::MirrorsPrimary([NanoKvmDisplayLayout]::Screens($db)) -ne $saved) {throw 'Database mismatch'}
    if ([NanoKvmDisplayLayout]::MirrorsPrimary([NanoKvmDisplayLayout]::Screens($cur)) -ne $live) {throw 'Active mismatch'}
    if (!$live) {[NanoKvmDisplayLayout]::RequireExtended($cur)}
    if ($cur.Modes[1].sourceX -ne 1920) {throw 'Monitor moved'}
    if ((Test-Path "$PSScriptRoot\Timenti\NanoKVM\startup-hdmi.txt") -ne $saved) {throw 'Marker mismatch'}
}
foreach($fault in 'reject','wrong','move','save','wrong-saved') {
    [NanoKvmDisplayLayout]::Fault=$fault
    $failed=$false
    try { & "$PSScriptRoot\Login-HDMI.ps1" } catch { $failed=$true }
    if (!$failed) {throw "Missed failure $fault"}
    Check-State $false $false
}
[NanoKvmDisplayLayout]::Fault=''
# Saved extended layout plus active clone, as reported by the Windows driver.
$null=[NanoKvmDisplayLayout]::Mirror('output2','output0')
[NanoKvmDisplayLayout]::KeepStartupMirror=$true
Check-State $false $true
$savedWrites=[NanoKvmDisplayLayout]::Saves
foreach($fault in 'reject','shift-hdmi','shift-physical') {
    [NanoKvmDisplayLayout]::Fault=$fault
    $failed=$false
    try { [NanoKvmDisplayLayout]::SetDefaultExtended() } catch { $failed=$true }
    if (!$failed) {throw "Extension should reject $fault"}
    Check-State $false $true
}
[NanoKvmDisplayLayout]::Fault=''
[NanoKvmDisplayLayout]::SetDefaultExtended()
Check-State $false $false
if ([NanoKvmDisplayLayout]::Saves -ne $savedWrites) {throw 'Changed startup layout'}
[NanoKvmDisplayLayout]::KeepStartupMirror=$false
& "$PSScriptRoot\Login-HDMI.ps1"
Check-State $true $false
[NanoKvmDisplayLayout]::Boot()
Check-State $true $true
[NanoKvmDisplayLayout]::KeepStartupMirror=$true
[NanoKvmDisplayLayout]::SetDefaultExtended()
Check-State $true $false
$savedWrites=[NanoKvmDisplayLayout]::Saves
foreach($fault in 'reject','wrong','move') {
    [NanoKvmDisplayLayout]::Fault=$fault
    $failed=$false
    try { $null=[NanoKvmDisplayLayout]::Mirror('output2','output0') } catch { $failed=$true }
    if (!$failed) {throw "Mirror should reject $fault"}
    Check-State $true $false
}
[NanoKvmDisplayLayout]::Fault=''
foreach($target in 0,1,0) {
    $cur=[NanoKvmDisplayLayout]::Mirror('output2',"output$target")
    $screens=[NanoKvmDisplayLayout]::Screens($cur)
    if ($cur.Paths[2].target.rotation -ne $cur.Paths[$target].target.rotation) {throw 'Wrong rotation'}
    if ($screens[2].DesktopSource -ne $screens[$target].DesktopSource -or
        $screens[0].DesktopSource -eq $screens[1].DesktopSource) {throw 'Wrong mirror output'}
    if ([NanoKvmDisplayLayout]::Saves -ne $savedWrites) {throw 'Logon layout changed'}
}
Check-State $true $true
[NanoKvmDisplayLayout]::SetDefaultExtended()
Check-State $true $false
& "$PSScriptRoot\Login-HDMI.ps1"
Check-State $false $false
. "$PSScriptRoot\MonitorInventory.ps1"
$root=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM'
$null=[NanoKvmDisplayLayout]::Mirror('output2','output0')
foreach($fault in 'reject','save','wrong-saved') {
    [NanoKvmDisplayLayout]::Fault=$fault
    $failed=$false
    try {Save-TidStartupClone $root 'output2' 'LG'} catch {$failed=$true}
    if (!$failed) {throw "Missed startup failure $fault"}
    Check-State $false $true
}
[NanoKvmDisplayLayout]::Fault=''
$failed=$false
try { Save-TidStartupClone $root 'output2' 'Samsung' } catch {$failed=$true}
if (!$failed) {throw 'Incorrect physical target accepted'}
Check-State $false $true
$result=Save-TidStartupClone $root 'output2' 'LG'
if ($result -notlike 'saved-primary-clone*') {throw 'Clone not saved'}
Check-State $true $true
[NanoKvmDisplayLayout]::Boot()
Check-State $true $true
if ((Save-TidStartupClone $root 'output2' 'LG') -ne 'already-mirrored') {throw 'Not idempotent'}
"""


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class BootDisplayTest(unittest.TestCase):
    def test_driver(self):
        src = Path(__file__).resolve().parents[1] / "windows"
        topology = (src / "NanoKVM-DisplayTopology.ps1").read_text("utf-8-sig")
        topology = topology[:topology.index('[DllImport(')] + DRIVER + topology[topology.index('    public static Screen[] Screens'):]
        self.assertNotIn("DllImport", topology)
        setup = (src / "Login-HDMI.ps1").read_text("utf-8-sig")
        setup = setup[:setup.index("Add-Type")] + setup[setup.index("& (Join-Path"):]
        setup = setup.replace("[TidConsole]::State()", "'unlocked'")
        setup = setup[:setup.index("if ([Windows.Forms.MessageBox]")] + setup[setup.index("$enable=!"):]
        setup = setup[:setup.index("$note=if")]
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            agent = folder / "Timenti/NanoKVM/Monitors"
            agent.mkdir(parents=True)
            for root in (folder, agent):
                (root / "NanoKVM-DisplayTopology.ps1").write_text(topology, "utf-8-sig")
                (root / "windows-monitor-agent.ps1").write_text("# fixture", "ascii")
            inventory=(src / "MonitorInventory.ps1").read_text("utf-8-sig").replace("[TidConsole]::State()", "'unlocked'")
            (folder / "MonitorInventory.ps1").write_text(inventory, "utf-8-sig")
            (folder / "Login-HDMI.ps1").write_text(setup, "utf-8-sig")
            (folder / "run.ps1").write_text(RUN, "utf-8-sig")
            subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", str(folder / "run.ps1")],
                           check=True, timeout=45, cwd=folder,
                           env={k:v for k,v in os.environ.items() if k.upper() != "PSMODULEPATH"})
