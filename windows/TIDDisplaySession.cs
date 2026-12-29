// Live monitor model shared by the Windows task and offline contract tests.
// The task owns all state on one STA thread. Never reuse inventory from disk.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Layout = NanoKvmDisplayLayout;
using Display = NanoKvmDisplayLayout.Screen;

internal sealed class TidSelection {
    internal bool Mirror, Limited;
    internal string Host = "";
    internal HashSet<string> Allowed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
    internal static TidSelection Parse(string json) {
        var p = new JavaScriptSerializer {MaxJsonLength=65536, RecursionLimit=6}
            .DeserializeObject(json) as Dictionary<string,object>;
        if(p==null || !object.Equals(p["schema"],1) || !(p["monitors"] is object[]))
            throw new InvalidDataException();
        var result = new TidSelection {Limited=true};
        object val;
        if(p.TryGetValue("mirror",out val)) result.Mirror=(bool)val;
        if(p.TryGetValue("host_id",out val) && val is string && Regex.IsMatch((string)val,@"\A[a-f0-9]{32}\z"))
            result.Host=(string)val;
        foreach(var id in (object[])p["monitors"]) {
            if(!(id is string) || !Regex.IsMatch((string)id,@"\Am[a-f0-9]{20}\z")) throw new InvalidDataException();
            result.Allowed.Add((string)id);
        }
        return result;
    }
    internal static string Id(string path) {
        using(var sha=SHA256.Create())
            return "m"+BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(path)),0,10)
                .Replace("-","").ToLowerInvariant();
    }
}

internal sealed class TidDisplay {
    internal string Path, Name;
    internal Rectangle Bounds;
    internal bool Hdmi, Mirrored;
    internal int Rotation;
}

internal sealed class TidDisplays : IDisposable {
    static readonly StringComparer Match = StringComparer.OrdinalIgnoreCase;
    readonly string root;
    readonly IPAddress local;
    readonly Stopwatch clock = Stopwatch.StartNew();
    readonly bool requireSelection;
    string clone="", failure="", signature="";
    long since;
    bool attempted;
    NanoKvmProjector projector;
    internal string Host="", Reason="unavailable", Revision=Guid.NewGuid().ToString("N");
    internal int Mode;
    internal List<TidDisplay> Items=new List<TidDisplay>();
    internal TidDisplays(string directory,IPAddress address,bool limited) {
        root=directory;local=address;requireSelection=limited;
    }
    static string ReadOptional(string path) {
        try {
            if((File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0 || new FileInfo(path).Length>65536)
                throw new InvalidDataException();
            return File.ReadAllText(path);
        } catch(FileNotFoundException){return null;}
    }
    internal static int Output(Display[] d,string path) {
        var known=d.Where(x=>x.IsNanoKvm || Regex.IsMatch(x.DevicePath??"","DISPLAY#SPD330[35]#",RegexOptions.IgnoreCase)).ToArray();
        var chosen=d.Where(x=>!String.IsNullOrEmpty(path)&&Match.Equals(x.DevicePath,path)).ToArray();
        if(chosen.Length==0) chosen=known;
        if(chosen.Length!=1 || known.Any(x=>x!=chosen[0]) || d.Any(x=>String.IsNullOrWhiteSpace(x.DevicePath)) ||
           d.Select(x=>x.DevicePath).Distinct(Match).Count()!=d.Length) return -1;
        return Array.IndexOf(d,chosen[0]);
    }
    internal static List<TidDisplay> Describe(Layout.Layout layout,Display[] d,int output,TidSelection pref) {
        var all=new List<TidDisplay>();
        if(output<0 || layout.Paths.Length!=d.Length) return all;
        for(int i=0;i<d.Length;i++) {
            var p=layout.Paths[i];
            if(p.source.mode>=layout.Modes.Length) throw new InvalidDataException();
            var m=layout.Modes[p.source.mode];
            if(m.type!=1 || m.sourceWidth==0 || m.sourceHeight==0 || p.target.rotation<1 || p.target.rotation>4)
                throw new InvalidDataException();
            int w=checked((int)m.sourceWidth), h=checked((int)m.sourceHeight), turn=90*(p.target.rotation-1);
            all.Add(new TidDisplay {Path=d[i].DevicePath, Name=(d[i].Name??"").Trim(), Hdmi=i==output, Rotation=turn,
                Bounds=new Rectangle(m.sourceX,m.sourceY,turn%180==0?w:h,turn%180==0?h:w)});
        }
        var result=new List<TidDisplay>();
        var hdmi=all[output];
        var groups=Enumerable.Range(0,d.Length).Where(i=>i!=output).GroupBy(i=>d[i].DesktopSource).ToArray();
        foreach(var g in groups) {
            var item=all[g.First()];
            if(g.Key==d[output].DesktopSource) {
                if(!pref.Mirror || g.Count()!=1 || item.Rotation!=hdmi.Rotation || item.Bounds!=hdmi.Bounds)
                    return new List<TidDisplay>();
                item.Mirrored=true;
            }
            if(pref.Mirror && g.Count()!=1) return new List<TidDisplay>();
            item.Path=String.Join("|",g.Select(i=>all[i].Path).OrderBy(x=>x,Match));
            item.Name=String.Join(" / ",g.Select(i=>all[i].Name).Where(x=>x.Length>0).Distinct(Match).OrderBy(x=>x,Match));
            if(!pref.Limited || pref.Allowed.Contains(TidSelection.Id(item.Path))) result.Add(item);
        }
        result=result.OrderBy(x=>x.Bounds.Left).ThenBy(x=>x.Bounds.Top).ThenBy(x=>x.Path,Match).ToList();
        if(!pref.Mirror) result.Add(hdmi);
        return result;
    }
    bool Connected() {
        return NetworkInterface.GetAllNetworkInterfaces().Any(n=>n.OperationalStatus==OperationalStatus.Up &&
            n.GetIPProperties().UnicastAddresses.Any(ip=>local.Equals(ip.Address) &&
                ip.DuplicateAddressDetectionState==DuplicateAddressDetectionState.Preferred));
    }
    internal static bool FreeConsole() {
        Mutex existing;
        if(Mutex.TryOpenExisting(@"Local\TID-Startup-Display",out existing)) {existing.Dispose();return false;}
        return TidConsole.State()=="unlocked";
    }
    static string CloneKey(Display[] d,int hdmi) {
        if(hdmi<0) return "";
        var other=d.Where((x,i)=>i!=hdmi).ToArray();
        if(other.Select(x=>x.DesktopSource).Distinct().Count()!=other.Length ||
            !other.Any(x=>x.DesktopSource==d[hdmi].DesktopSource)) return "";
        return String.Join("|",d.Select(x=>x.DevicePath+"="+x.DesktopSource).OrderBy(x=>x));
    }
    void Extend(string path,string key) {
        var before=Layout.Read();
        var live=Layout.Screens(before);
        if(!FreeConsole() || key!=CloneKey(live,Output(live,path))) return;
        try {
            Layout.VerifiedOutput=path;
            Layout.KeepStartupMirror=Match.Equals((ReadOptional(Path.Combine(root,"..","startup-hdmi.txt"))??"").Trim(),path);
            if(Layout.KeepStartupMirror && !Layout.MirrorsPrimary(live))
                before=Layout.Mirror(path,live.Single(x=>x.IsPrimary&&!Match.Equals(x.DevicePath,path)).DevicePath);
            Layout.SetDefaultExtended();
            Layout.RequireExtended(Layout.Read());
        } catch {
            Layout.RequireSameTargets(before,Layout.Read());
            if(FreeConsole()) Layout.Set(before,false);
            throw;
        } finally {Layout.VerifiedOutput=null; Layout.KeepStartupMirror=false;}
    }
    void ClearProjection() {
        NanoMonitorMouse.Release();
        if(projector!=null){projector.Dispose();projector=null;}
    }
    internal void Refresh(string target=null,bool verify=false) {
        try {
            string json=ReadOptional(Path.Combine(root,"TID-Selection.json"));
            if(requireSelection && json==null) throw new InvalidDataException();
            var pref=json==null?new TidSelection():TidSelection.Parse(json);
            string preferred=(ReadOptional(Path.Combine(root,"hdmi-output.txt"))??"").Trim();
            var layout=Layout.Read();
            var displays=Layout.Screens(layout);
            int hdmi=Output(displays,preferred);
            string key=CloneKey(displays,hdmi);
            if((key!=""||pref.Mirror) && !FreeConsole()) throw new InvalidOperationException();
            if(pref.Mirror || clone!=key) {
                clone=pref.Mirror?"":key;since=clock.ElapsedMilliseconds;attempted=false;
            } else if(!verify && key!="" && !attempted && clock.ElapsedMilliseconds-since>=2500 && Connected()) {
                attempted=true;
                Extend(displays[hdmi].DevicePath,key);
                Refresh(null,true); return;
            }
            var entries=Describe(layout,displays,hdmi,pref);
            if(pref.Mirror && entries.Count>0) {
                var current=entries.SingleOrDefault(x=>x.Mirrored);
                var desired=target!=null?entries.Single(x=>x.Path==target):
                    current??entries.FirstOrDefault(x=>x.Bounds.Location==Point.Empty)??entries[0];
                if(desired!=current) {
                    string attempt=displays[hdmi].DevicePath+"|"+desired.Path+"|"+key;
                    if(verify || (target==null && attempt==failure) || !Connected() || !FreeConsole())
                        throw new InvalidOperationException();
                    failure=attempt;
                    ClearProjection();
                    Layout.Mirror(displays[hdmi].DevicePath,desired.Path);
                    Refresh(desired.Path,true); return;
                }
                failure="";
            }
            Publish(entries,pref);
        } catch { Invalidate(); throw; }
    }
    internal void Publish(List<TidDisplay> entries,TidSelection pref) {
        string reason=entries.Count==0?"hdmi_unidentified":pref.Mirror?"mirrored":"ready";
        string current=reason+":"+pref.Host+":"+String.Join("\n",entries.Select(x=>
            x.Path+"\t"+x.Name+"\t"+x.Bounds+"\t"+x.Rotation+"\t"+x.Hdmi));
        if(signature!=current){
            ClearProjection();Revision=Guid.NewGuid().ToString("N");signature=current;
            Mode=entries.FindIndex(x=>x.Hdmi)+1;
        }
        Items=entries;Host=pref.Host;Reason=reason;
        if(pref.Mirror) Mode=entries.FindIndex(x=>x.Mirrored)+1;
    }
    internal object Report() {
        var result=new Dictionary<string,object>{
            {"monitors",Items.Select((x,i)=>new {id=i+1,name=x.Name==""?"Desktop "+(i+1):x.Name.Substring(0,Math.Min(120,x.Name.Length)),hdmi=x.Hdmi}).ToArray()},
            {"revision",Revision},{"mode",Mode==0?null:(object)Mode},{"reason",Reason}};
        if(Mode>0) {
            var active=Items[Mode-1];
            if(Reason=="mirrored") result.Add("rotation",active.Rotation);
            else if(!active.Hdmi){
                var h=Items.Single(x=>x.Hdmi).Bounds;
                var b=active.Bounds;
                if(b.Width*h.Height!=h.Width*b.Height)result.Add("projection",new[]{b.Width,b.Height});
            }
        }
        return result;
    }
    internal void Select(int mode,string revision) {
        Refresh();
        if((revision!=null && Revision!=revision) || mode<1 || mode>Items.Count || Mode==mode) return;
        if(!FreeConsole())throw new InvalidOperationException();
        var entry=Items[mode-1];
        NanoMonitorMouse.Release();
        if(Reason=="mirrored") { Refresh(entry.Path);return; }
        if(entry.Hdmi) {if(projector!=null)projector.Hide();}
        else {
            if(projector==null)projector=new NanoKvmProjector(Items.Single(x=>x.Hdmi).Bounds);
            projector.Show(entry.Bounds);
        }
        Mode=mode;
    }
    internal IEnumerable<Screen> Visible() {
        return Screen.AllScreens.Where(x=>Items.Any(y=>y.Bounds==x.Bounds)).OrderBy(x=>x.DeviceName);
    }
    internal Screen Find(int index){
        return index<1?null:Visible().FirstOrDefault(x=>x.DeviceName.EndsWith("DISPLAY"+index,StringComparison.OrdinalIgnoreCase));
    }
    void Invalidate() {
        if(signature!="") Revision=Guid.NewGuid().ToString("N");
        Items.Clear(); Mode=0; Host=signature="";Reason="unavailable";ClearProjection();
    }
    public void Dispose(){ClearProjection();}
}

