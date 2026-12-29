[CmdletBinding()]
param(
    [ValidateSet('List','SaveExtended','Extend','Clone','LoadTypes')][string]$Action = 'List',
    [string]$MonitorPath,
    [string]$SnapshotPath = (Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\extended-displays.json'),
    [switch]$ValidateOnly
)
$ErrorActionPreference = 'Stop'
if (-not ('NanoKvmDisplayLayout' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Linq;
using System.Runtime.InteropServices;

public static class NanoKvmDisplayLayout {
    public static string VerifiedOutput;
    public static bool KeepStartupMirror;
    const uint ActivePaths = 2, Supplied = 0x20, Validate = 0x40, Apply = 0x80;
    const uint AllowChanges = 0x400, ExtendedTopology = 4;
    const uint NoMode = 0xffffffff;

    [StructLayout(LayoutKind.Sequential)] public struct Luid { public uint low; public int high; }
    [StructLayout(LayoutKind.Sequential)] public struct Rational { public uint numerator, denominator; }
    [StructLayout(LayoutKind.Sequential)] public struct Source {
        public Luid adapter; public uint id, mode, flags;
    }
    [StructLayout(LayoutKind.Sequential)] public struct Target {
        public Luid adapter; public uint id, mode;
        public int technology, rotation, scaling;
        public Rational refresh;
        public int scanline, available;
        public uint flags;
    }
    [StructLayout(LayoutKind.Sequential)] public struct DisplayPath {
        public Source source; public Target target; public uint flags;
    }
    [StructLayout(LayoutKind.Explicit, Size = 64)] public struct Mode {
        [FieldOffset(0)] public uint type;
        [FieldOffset(4)] public uint id;
        [FieldOffset(8)] public Luid adapter;
        [FieldOffset(16)] public ulong unionAlignment;
        [FieldOffset(16)] public uint sourceWidth;
        [FieldOffset(20)] public uint sourceHeight;
        [FieldOffset(28)] public int sourceX;
        [FieldOffset(32)] public int sourceY;
    }
    [StructLayout(LayoutKind.Sequential)] public struct Header {
        public uint type, size; public Luid adapter; public uint id;
    }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] public struct TargetName {
        public Header header;
        public uint flags;
        public int technology;
        public ushort manufacturer, product;
        public uint connector;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=64)] public string friendly;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=128)] public string devicePath;
    }
    public sealed class Screen {
        public string Name { get; set; }
        public string DevicePath { get; set; }
        public string DesktopSource { get; set; }
        public bool IsNanoKvm { get; set; }
        public bool IsPrimary { get; set; }
    }
    public sealed class Layout {
        public DisplayPath[] Paths;
        public Mode[] Modes;
    }

    [DllImport("user32.dll")] static extern int GetDisplayConfigBufferSizes(uint flags,uint[] paths,uint[] modes);
    [DllImport("user32.dll")] static extern int QueryDisplayConfig(uint flags,ref uint paths,
        [Out] DisplayPath[] result,ref uint modes,[Out] Mode[] info,IntPtr topology);
    [DllImport("user32.dll")] static extern int SetDisplayConfig(uint paths,[In] DisplayPath[] values,
        uint modes,[In] Mode[] info,uint flags);
    [DllImport("user32.dll")] static extern int DisplayConfigGetDeviceInfo(ref TargetName info);

    static void Check(int error, string stage) {
        if (error != 0) throw new Win32Exception(error, stage + " (Windows " + error + ")");
    }
    static string SourceKey(Source s) { return s.adapter.high + ":" + s.adapter.low + ":" + s.id; }
    static bool SameAdapter(Luid a,Luid b) { return a.low==b.low && a.high==b.high; }

    [DllImport("user32.dll", EntryPoint="QueryDisplayConfig", ExactSpelling=true)]
    static extern int QuerySaved(uint flags,ref uint paths,[Out] DisplayPath[] result,
        ref uint modes,[Out] Mode[] info,out uint topology);
    const uint Database = 4, SaveToDatabase = 0x200;
    public static Layout Read() { return ReadPaths(ActivePaths); }
    public static Layout ReadSaved() { return ReadPaths(Database); }
    static Layout ReadPaths(uint queryFlags) {
        for (int attempt=0;attempt<5;attempt++) {
            var pathCount = new uint[1];
            var modeCount = new uint[1];
            Check(GetDisplayConfigBufferSizes(queryFlags,pathCount,modeCount),"Read display counts");
            uint p=pathCount[0],m=modeCount[0];
            var paths=new DisplayPath[p]; var modes=new Mode[m];
            uint topology;
            int error=queryFlags==Database
                ? QuerySaved(queryFlags,ref p,paths,ref m,modes,out topology)
                : QueryDisplayConfig(queryFlags,ref p,paths,ref m,modes,IntPtr.Zero);
            if(error==122) continue;
            Check(error,"Read active displays");
            return new Layout {Paths=paths.Take((int)p).ToArray(),Modes=modes.Take((int)m).ToArray()};
        }
        throw new InvalidOperationException("The display topology kept changing.");
    }

    public static Screen[] Screens(Layout layout) {
        return layout.Paths.Select(path => {
            var t=path.target;
            var info=new TargetName {header=new Header {type=2,size=(uint)Marshal.SizeOf(typeof(TargetName)),
                adapter=t.adapter,id=t.id}};
            Check(DisplayConfigGetDeviceInfo(ref info),"Read monitor identity");
            string name=info.friendly??"";
            string device=info.devicePath??"";
            return new Screen {Name=name, DevicePath=device, DesktopSource=SourceKey(path.source), IsPrimary=IsPrimary(layout,path.source),
                IsNanoKvm=!String.IsNullOrEmpty(VerifiedOutput) ? String.Equals(VerifiedOutput,device,StringComparison.OrdinalIgnoreCase) :
                    name.IndexOf("NanoKVM",StringComparison.OrdinalIgnoreCase)>=0 ||
                    device.IndexOf("DISPLAY#SPD3305#",StringComparison.OrdinalIgnoreCase)>=0 ||
                    device.IndexOf("DISPLAY#SPD3303#",StringComparison.OrdinalIgnoreCase)>=0};
        }).ToArray();
    }
    public static void RequireExtended(Layout layout) {
        var screens=Screens(layout);
          if(screens.Length<2 || screens.Count(screen=>screen.IsNanoKvm)!=1 ||
           screens.Select(screen=>screen.DesktopSource).Distinct().Count()!=screens.Length)
              throw new InvalidOperationException("Expected a separate NanoKVM target and at least one extended physical display.");
    }
    public static void RequireSameTargets(Layout reference, Layout current) {
        var a=Screens(reference).Select(s=>s.DevicePath).OrderBy(s=>s,StringComparer.OrdinalIgnoreCase);
        var b=Screens(current).Select(s=>s.DevicePath).OrderBy(s=>s,StringComparer.OrdinalIgnoreCase);
        if(!a.SequenceEqual(b,StringComparer.OrdinalIgnoreCase)) throw new InvalidOperationException("Connected displays changed. Capture the extended layout again.");
    }
    public static Layout Duplicate(Layout extended, string monitorPath) {
        RequireExtended(extended);
        return MirrorLayout(extended, Screens(extended), monitorPath);
    }
    // Both an extended desktop and a live mirror can be the starting point.
    // Leave the physical desktop coordinates and the saved logon layout alone.
    public static Layout MirrorLayout(Layout extended, Screen[] screens, string monitorPath) {
        if(screens.Length!=extended.Paths.Length || screens.Count(s=>s.IsNanoKvm)!=1 ||
           screens.Where(s=>!s.IsNanoKvm).Select(s=>s.DesktopSource).Distinct().Count()!=screens.Length-1)
            throw new InvalidOperationException("Ambiguous physical displays.");
        int kvm=Array.FindIndex(screens,s=>s.IsNanoKvm);
        int selected=Array.FindIndex(screens,s=>!s.IsNanoKvm&&string.Equals(s.DevicePath,monitorPath,StringComparison.OrdinalIgnoreCase));
        if(selected<0) throw new ArgumentException("Choose the DevicePath of a physical monitor from List.");
        var copy=(DisplayPath[])extended.Paths.Clone();
        if(!SameAdapter(copy[kvm].target.adapter,copy[selected].source.adapter))
            throw new InvalidOperationException("The source and NanoKVM use different GPU adapters.");
        copy[kvm].source=copy[selected].source;
        // Match the source orientation or Windows can move a portrait desktop.
        copy[kvm].target.rotation=copy[selected].target.rotation;
        copy[kvm].target.mode=NoMode;
        return new Layout {Paths=copy,Modes=extended.Modes};
    }
    public static Layout Mirror(string output,string display) {
        var prior=VerifiedOutput;
        try {
            VerifiedOutput=output;
            var before=Read();
            var screens=Screens(before);
            string geometry=Geometry(before,screens,false);
            var target=MirrorLayout(before,screens,display);
            Set(target,true);
            try {
                Set(target,false);
                var live=Read();
                RequireSameTargets(before,live);
                var now=Screens(live);
                if(Geometry(live,now,false)!=geometry ||
                   live.Paths[Array.FindIndex(now,s=>s.IsNanoKvm)].target.rotation!=
                   live.Paths[Array.FindIndex(now,s=>s.DevicePath==display)].target.rotation ||
                   now.Single(s=>s.IsNanoKvm).DesktopSource!=now.Single(s=>s.DevicePath==display).DesktopSource)
                    throw new InvalidOperationException("Mirror verification failed.");
                return live;
            } catch {
                RequireSameTargets(before,Read());
                Set(before,false);
                throw;
            }
        } finally { VerifiedOutput=prior; }
    }

    static bool IsPrimary(Layout layout, Source source) {
        return source.mode<layout.Modes.Length && layout.Modes[source.mode].type==1 &&
            layout.Modes[source.mode].sourceX==0 && layout.Modes[source.mode].sourceY==0;
    }

    public static Layout RouteAbsoluteInput(Layout layout) {
        int kvm=Array.FindIndex(Screens(layout),screen=>screen.IsNanoKvm);
        if(kvm<0) throw new InvalidOperationException("NanoKVM target unavailable.");
        var index=layout.Paths[kvm].source.mode;
        if(index>=layout.Modes.Length || layout.Modes[index].type!=1)
            throw new InvalidOperationException("NanoKVM desktop source mode unavailable.");
        var origin=layout.Modes[index];
        var modes=(Mode[])layout.Modes.Clone();
        for(int i=0;i<modes.Length;i++) {
            if(modes[i].type!=1) continue;
            modes[i].sourceX-=origin.sourceX;
            modes[i].sourceY-=origin.sourceY;
        }
        return new Layout {Paths=layout.Paths,Modes=modes};
    }

    // Compare by output identity, not driver path order or volatile source IDs.
    public static string Geometry(Layout layout, Screen[] screens, bool includeKvm) {
        if(layout.Paths.Length!=screens.Length || screens.Count(s=>s.IsNanoKvm)!=1 ||
           screens.Length<2 || screens.Any(s=>String.IsNullOrEmpty(s.DevicePath)) ||
           screens.Select(s=>s.DevicePath).Distinct(StringComparer.OrdinalIgnoreCase).Count()!=screens.Length)
            throw new InvalidOperationException("Ambiguous display set.");
        var keys=new List<string>();
        for(int i=0;i<screens.Length;i++) {
            var s=screens[i];
            if(s.IsNanoKvm && !includeKvm) continue;
            uint idx=layout.Paths[i].source.mode;
            if(idx>=layout.Modes.Length || layout.Modes[idx].type!=1)
                throw new InvalidOperationException("Incomplete display layout.");
            var m=layout.Modes[idx];
            if(m.sourceWidth==0 || m.sourceHeight==0)
                throw new InvalidOperationException("Empty desktop rectangle.");
            keys.Add(String.Join("|",s.DevicePath.ToUpperInvariant(),m.sourceX,m.sourceY,
                m.sourceWidth,m.sourceHeight,layout.Paths[i].target.rotation));
        }
        keys.Sort(StringComparer.Ordinal);
        return String.Join("\n",keys);
    }
    public static bool MirrorsPrimary(Screen[] screens) {
        var main=screens.Where(s=>!s.IsNanoKvm && s.IsPrimary).ToArray();
        var kvm=screens.Where(s=>s.IsNanoKvm).ToArray();
        return main.Length==1 && kvm.Length==1 && kvm[0].IsPrimary &&
            kvm[0].DesktopSource==main[0].DesktopSource &&
            screens.Where(s=>!s.IsNanoKvm).Select(s=>s.DesktopSource).Distinct().Count()==screens.Length-1;
    }
    public static void Save(Layout layout) {
        Set(layout,true);
        Check(SetDisplayConfig((uint)layout.Paths.Length,layout.Paths,(uint)layout.Modes.Length,
            layout.Modes,Supplied|AllowChanges|Apply|SaveToDatabase),"Save startup display layout");
    }
    public static void Set(Layout layout, bool validateOnly) {
        uint flags=Supplied|AllowChanges;
        Check(SetDisplayConfig((uint)layout.Paths.Length,layout.Paths,(uint)layout.Modes.Length,layout.Modes,flags|Validate),
            "Validate the requested display layout");
        if(!validateOnly)
            Check(SetDisplayConfig((uint)layout.Paths.Length,layout.Paths,(uint)layout.Modes.Length,layout.Modes,flags|Apply),
                "Apply the requested display layout");
    }
    public static void SetDefaultExtended() {
        var active=Read();
        var screens=Screens(active);
        int kvm=Array.FindIndex(screens,s=>s.IsNanoKvm);
        if(kvm<0) throw new InvalidOperationException("NanoKVM target unavailable.");
        var physical=active.Paths.Where((p,i)=>i!=kvm).Select(p=>SourceKey(p.source)).ToArray();
        var current=active.Paths[kvm];
        var candidates=ReadPaths(1).Paths.Where(p=>SameAdapter(p.target.adapter,current.target.adapter)
            && p.target.id==current.target.id && !physical.Contains(SourceKey(p.source)));
        // The topology picker can replace the last saved configuration. Keep a
        // saved primary clone intact by applying only a temporary supplied layout.
        if(KeepStartupMirror) {
            if(!MirrorsPrimary(screens)) throw new InvalidOperationException("The startup mirror changed.");
            var saved=ReadSaved();
            var stored=Screens(saved);
            RequireSameTargets(active,saved);
            string physicalLayout=Geometry(active,screens,false);
            string savedLayout=Geometry(saved,stored,true);
            bool savedClone=MirrorsPrimary(stored);
            if(!savedClone) RequireExtended(saved);
            if(savedClone ? savedLayout==Geometry(active,screens,true) :
                            Geometry(saved,stored,false)==physicalLayout) {
                // Windows may already have saved the separate desktop. Only
                // borrow its HDMI rectangle. Keep live timings and source IDs.
                var prior=saved.Paths[Array.FindIndex(stored,s=>s.IsNanoKvm)];
                foreach(var candidate in candidates.OrderByDescending(p=>SourceKey(p.source)==SourceKey(prior.source))) {
                    var temporary=(DisplayPath[])active.Paths.Clone();
                    temporary[kvm].source=candidate.source;
                    var trial=new Layout {Paths=temporary,Modes=active.Modes};
                    if(savedClone) {
                        temporary[kvm].source.mode=NoMode;
                        temporary[kvm].target.mode=NoMode;
                        temporary[kvm].target.rotation=1;
                        temporary[kvm].flags=1;
                    } else {
                        var desktop=saved.Modes[prior.source.mode];
                        desktop.id=candidate.source.id;
                        desktop.adapter=candidate.source.adapter;
                        temporary[kvm].source.mode=(uint)active.Modes.Length;
                        temporary[kvm].target.rotation=prior.target.rotation;
                        trial.Modes=active.Modes.Concat(new[]{desktop}).ToArray();
                    }
                    try { Set(trial,true); } catch(Win32Exception) { continue; }
                    try {
                        Set(trial,false);
                        var live=Read();
                        RequireSameTargets(active,live);
                        RequireExtended(live);
                        var db=ReadSaved();
                        if(Geometry(live,Screens(live),false)!=physicalLayout ||
                           (!savedClone && Geometry(live,Screens(live),true)!=savedLayout) ||
                           MirrorsPrimary(Screens(db))!=savedClone ||
                           Geometry(db,Screens(db),true)!=savedLayout)
                            throw new InvalidOperationException("Display verification failed.");
                        return;
                    } catch {
                        RequireSameTargets(active,Read());
                        Set(active,false);
                        throw;
                    }
                }
                throw new InvalidOperationException("Cannot safely extend the startup mirror.");
            }
            throw new InvalidOperationException("Saved display layout differs from the active mirror.");
        }
        foreach(var candidate in candidates) {
            var paths=(DisplayPath[])active.Paths.Clone();
            paths[kvm].source=candidate.source;
            paths[kvm].target.rotation=1;
            for(int i=0;i<paths.Length;i++) {
                paths[i].flags=1;
                paths[i].source.mode=NoMode;
                paths[i].target.mode=NoMode;
            }
            const uint topologySupplied=0x10, allowOrderChanges=0x2000;
            uint flags=topologySupplied|allowOrderChanges;
            if(SetDisplayConfig((uint)paths.Length,paths,0,null,flags|Validate)!=0) continue;
            if(SetDisplayConfig((uint)paths.Length,paths,0,null,flags|Apply)!=0) continue;
            try { RequireExtended(Read()); return; }
            catch(InvalidOperationException) { Set(active,false); }
        }
        throw new InvalidOperationException("Windows could not assign a separate desktop source to the NanoKVM HDMI output.");
    }

    public static string[] Encode(Layout layout) { return new []{Pack(layout.Paths),Pack(layout.Modes)}; }
    public static Layout Decode(string paths,string modes) {
        return new Layout {Paths=Unpack<DisplayPath>(paths),Modes=Unpack<Mode>(modes)};
    }
    static string Pack<T>(T[] data) where T:struct {
        int size=Marshal.SizeOf(typeof(T));
        var bytes=new byte[data.Length*size];
        var handle=GCHandle.Alloc(data,GCHandleType.Pinned);
        try { Marshal.Copy(handle.AddrOfPinnedObject(),bytes,0,bytes.Length); }
        finally { handle.Free(); }
        return Convert.ToBase64String(bytes);
    }
    static T[] Unpack<T>(string text) where T:struct {
        var bytes=Convert.FromBase64String(text);
        int size=Marshal.SizeOf(typeof(T));
        if(bytes.Length==0 || bytes.Length%size!=0 || bytes.Length>262144) throw new ArgumentException("Invalid display snapshot.");
        var data=new T[bytes.Length/size];
        var handle=GCHandle.Alloc(data,GCHandleType.Pinned);
        try { Marshal.Copy(bytes,0,handle.AddrOfPinnedObject(),bytes.Length); }
        finally { handle.Free(); }
        return data;
    }
}
'@
}
if ($Action -eq 'LoadTypes') { return }
$current = [NanoKvmDisplayLayout]::Read()
if ($Action -eq 'List') {
    [NanoKvmDisplayLayout]::Screens($current)
    return
}
if ($Action -eq 'SaveExtended') {
    [NanoKvmDisplayLayout]::RequireExtended($current)
    [NanoKvmDisplayLayout]::Set($current, $true)
    if ($ValidateOnly) { return }
    $data = [NanoKvmDisplayLayout]::Encode($current)
    $snapshot = [IO.Path]::GetFullPath($SnapshotPath)
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($snapshot))
    $pending = $snapshot + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $json = @{ paths=$data[0]; modes=$data[1] } | ConvertTo-Json -Compress
        [IO.File]::WriteAllText($pending,$json)
        if ([IO.File]::Exists($snapshot)) {
            [IO.File]::Replace($pending,$snapshot,$null)
        } else {
            [IO.File]::Move($pending,$snapshot)
        }
    } finally {
        if ([IO.File]::Exists($pending)) { [IO.File]::Delete($pending) }
    }
    return
}
if ($Action -eq 'Clone' -and !$MonitorPath) { throw 'Specify a physical monitor DevicePath from List.' }
if ($Action -eq 'Extend' -and !(Test-Path -LiteralPath $SnapshotPath)) {
    if ($ValidateOnly) { throw 'Save an extended layout before validating restore.' }
    $present = @([NanoKvmDisplayLayout]::Screens($current))
    if ($present.Count -lt 2 -or @($present | Where-Object IsNanoKvm).Count -ne 1) {
        throw 'A NanoKVM target and a physical display are required.'
    }
    try {
        [NanoKvmDisplayLayout]::SetDefaultExtended()
        [NanoKvmDisplayLayout]::RequireExtended([NanoKvmDisplayLayout]::Read())
    } catch {
        [NanoKvmDisplayLayout]::Set($current,$false)
        throw
    }
    return
}
$stored = Get-Content -LiteralPath $SnapshotPath -Raw | ConvertFrom-Json
$extended = [NanoKvmDisplayLayout]::Decode($stored.paths,$stored.modes)
[NanoKvmDisplayLayout]::RequireSameTargets($extended,$current)
[NanoKvmDisplayLayout]::RequireExtended($extended)
$target = if ($Action -eq 'Clone') {
    [NanoKvmDisplayLayout]::Duplicate($extended,$MonitorPath)
} else {
    $extended
}
$target = [NanoKvmDisplayLayout]::RouteAbsoluteInput($target)
[NanoKvmDisplayLayout]::Set($target,$true)
if ($ValidateOnly) { return }
try {
    [NanoKvmDisplayLayout]::Set($target,$false)
    $actual = [NanoKvmDisplayLayout]::Read()
    [NanoKvmDisplayLayout]::RequireSameTargets($extended,$actual)
    if (!(@([NanoKvmDisplayLayout]::Screens($actual) | Where-Object IsNanoKvm)[0].IsPrimary)) {
        throw 'Windows did not route absolute mouse input to the captured HDMI desktop.'
    }
    if ($Action -eq 'Extend') { [NanoKvmDisplayLayout]::RequireExtended($actual) }
    else {
        $screens = @([NanoKvmDisplayLayout]::Screens($actual))
        $kvm = $screens | Where-Object IsNanoKvm
        $primary = $screens | Where-Object DevicePath -eq $MonitorPath
        if (!$primary -or $kvm.DesktopSource -ne $primary.DesktopSource) {
            throw 'Windows did not route the selected desktop to NanoKVM.'
        }
    }
} catch {
    [NanoKvmDisplayLayout]::Set($current,$false)
    throw
}
