// TID Host monitor task. One GUI-subsystem process, one STA, one USB address.
// No PowerShell at logon. No command-line input or user data in diagnostics.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyVersion("24.0.0.0")]

// A sample for the existing authenticated display reply. No hooks, window
// titles, input characters, history, clipboard access, or new listener.
internal static class TidKeyboard {
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [StructLayout(LayoutKind.Sequential)]
    struct GuiThreadInfo {
        internal uint Size,Flags;
        internal IntPtr Active,Focus,Capture,MenuOwner,MoveSize,Caret;
        internal int Left,Top,Right,Bottom;
    }
    [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(uint thread,ref GuiThreadInfo info);
    internal static IntPtr Focused(IntPtr window) {
        var info=new GuiThreadInfo{Size=(uint)Marshal.SizeOf(typeof(GuiThreadInfo))};
        return GetGUIThreadInfo(0,ref info) && info.Active==window ? info.Focus : IntPtr.Zero;
    }
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window,IntPtr unused);
    [DllImport("user32.dll")] static extern IntPtr GetKeyboardLayout(uint thread);
    [DllImport("user32.dll")] static extern short GetKeyState(int key);
    [DllImport("user32.dll")] static extern IntPtr OpenInputDesktop(uint flags,bool inherit,uint access);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]
    static extern bool GetUserObjectInformation(IntPtr handle,int index,StringBuilder buffer,int length,out int needed);

    internal static bool RegularDesktop() {
        var desktop=OpenInputDesktop(0,false,1); // DESKTOP_READOBJECTS
        if(desktop==IntPtr.Zero)return false;
        try {
            var name=new StringBuilder(64);
            int needed;
            return GetUserObjectInformation(desktop,2,name,128,out needed)
                && String.Equals(name.ToString(),"Default",StringComparison.OrdinalIgnoreCase);
        } finally {CloseDesktop(desktop);}
    }

    internal static Dictionary<string,object> Pack(uint hkl,short caps,short num,short scroll) {
        if((hkl & 65535)==0)return null;
        return new Dictionary<string,object>{
            {"layout",hkl.ToString("x8")},{"capsLock",(caps&1)!=0},
            {"numLock",(num&1)!=0},{"scrollLock",(scroll&1)!=0}};
    }

    internal static Dictionary<string,object> Read() {
        if(!TidDisplays.FreeConsole() || !RegularDesktop())return null;
        var window=GetForegroundWindow();
        if(window==IntPtr.Zero)return null;
        // Windows 11 can host the editor on a separate thread from its title bar.
        var focus=Focused(window);
        if(focus==IntPtr.Zero)return null;
        uint thread=GetWindowThreadProcessId(focus,IntPtr.Zero);
        if(thread==0)return null;
        var layout=GetKeyboardLayout(thread);
        // The STA processes its own Windows messages before accepting the request.
        // Only read the toggle bits of the three LEDs. Never attach input queues.
        var sample=Pack(unchecked((uint)layout.ToInt64()),GetKeyState(20),GetKeyState(144),GetKeyState(145));
        if(window!=GetForegroundWindow() || focus!=Focused(window) || thread!=GetWindowThreadProcessId(focus,IntPtr.Zero)
            || layout!=GetKeyboardLayout(thread) || !RegularDesktop() || !TidDisplays.FreeConsole())return null;
        return sample;
    }
}

internal sealed class TidMonitorAgent {
    static readonly string Root=AppDomain.CurrentDomain.BaseDirectory;
    static readonly Stopwatch Clock=Stopwatch.StartNew();
    static readonly long Start=Process.GetCurrentProcess().StartTime.ToUniversalTime().Ticks;
    static readonly long[] Times={Start,Math.Max(0,(DateTime.UtcNow.Ticks-Start)/10000),0,0,0,0,0,0};
    static readonly UTF8Encoding Utf8=new UTF8Encoding(false,true);
    static readonly JavaScriptSerializer Json=new JavaScriptSerializer{MaxJsonLength=16384,RecursionLimit=6};
    readonly IPAddress local, peer;
    readonly byte[] key;
    readonly TidDisplays displays;
    long lastInput;

    internal static IPAddress Private(string s) {
        IPAddress addr;
        if(!IPAddress.TryParse(s,out addr) || addr.ToString()!=s)throw new InvalidDataException();
        byte[] b=addr.GetAddressBytes();
        if(b.Length!=4 || b[3]==0 || b[3]==255 || !(b[0]==10 || b[0]==169&&b[1]==254 ||
            b[0]==192&&b[1]==168 || b[0]==172&&b[1]>=16&&b[1]<=31)) throw new InvalidDataException();
        return addr;
    }
    static string ReadLocal(string name,int max) {
        string path=Path.Combine(Root,name);
        if((File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0 || new FileInfo(path).Length>max)
            throw new InvalidDataException();
        return File.ReadAllText(path).Trim();
    }
    // Existing TID paired application key, stored by the installer for the current Windows user.
    // Keep it process-local and never put it in the command line, log or environment.
    static byte[] PairingKey() {
        string hex=ReadLocal("token.dpapi",8192);
        if(hex.Length%2!=0 || !Regex.IsMatch(hex,@"\A[0-9a-fA-F]+\z"))throw new InvalidDataException();
        var protectedKey=new byte[hex.Length/2];
        for(int i=0;i<protectedKey.Length;i++) protectedKey[i]=Convert.ToByte(hex.Substring(2*i,2),16);
        byte[] source=ProtectedData.Unprotect(protectedKey,null,DataProtectionScope.CurrentUser);
        try {
            if(source.Length<64 || source.Length>256 || source.Length%2!=0) throw new InvalidDataException();
            for(int i=0;i<source.Length;i+=2){
                int c=source[i];
                if(source[i+1]!=0 || !(c>=48&&c<=57 || c>=65&&c<=90 || c>=97&&c<=122 || c==45 || c==95))
                    throw new InvalidDataException();
            }
            byte[] token=new byte[source.Length/2];
            for(int i=0;i<token.Length;i++) token[i]=source[i*2];
            return token;
        } finally {Array.Clear(source,0,source.Length);}
    }
    internal static bool Authorized(string value,byte[] token) {
        if(value==null || value.Length!=token.Length+7 || !value.StartsWith("Bearer ",StringComparison.Ordinal))return false;
        int diff=0;
        for(int i=0;i<token.Length;i++)diff|=value[7+i]^token[i];
        return diff==0;
    }
    TidMonitorAgent(IPAddress address,IPAddress device,byte[] secret,TidDisplays inventory) {
        local=address; peer=device; key=secret; displays=inventory;
    }
    static void Write(HttpListenerResponse response,byte[] bytes,string type) {
        response.ContentType=type;
        response.ContentLength64=bytes.Length;
        response.OutputStream.Write(bytes,0,bytes.Length);
    }
    static void Reply(HttpListenerResponse response,object data) {
        Write(response,Utf8.GetBytes(Json.Serialize(data)),"application/json");
    }
    static byte[] Capture(Screen screen) {
        var b=screen.Bounds;
        using(var pixels=new Bitmap(b.Width,b.Height)){
            using(var g=Graphics.FromImage(pixels))g.CopyFromScreen(b.Location,Point.Empty,b.Size);
            var scale=Math.Min(1,Math.Min(1600.0/b.Width,1000.0/b.Height));
            using(var frame=new Bitmap(pixels,Math.Max(1,(int)Math.Round(b.Width*scale)),Math.Max(1,(int)Math.Round(b.Height*scale))))
            using(var stream=new MemoryStream()) {frame.Save(stream,ImageFormat.Jpeg);return stream.ToArray();}
        }
    }
    static Dictionary<string,object> Read(HttpListenerRequest req,int limit,JavaScriptSerializer codec=null) {
        if(req.ContentLength64<2 || req.ContentLength64>limit ||
           !Regex.IsMatch(req.ContentType??"",@"\Aapplication/json(?:;|\z)",RegexOptions.IgnoreCase))return null;
        var raw=new byte[(int)req.ContentLength64];
        var timer=Stopwatch.StartNew();
        try {
            for(int offset=0;offset<raw.Length;) {
                int left=700-(int)timer.ElapsedMilliseconds;
                if(left<=0)return null;
                var op=req.InputStream.ReadAsync(raw,offset,raw.Length-offset);
                if(!op.Wait(left)||op.Result<=0)return null;
                offset+=op.Result;
            }
            return (codec??Json).DeserializeObject(Utf8.GetString(raw)) as Dictionary<string,object>;
        } catch {return null;}
    }
    internal static bool Number(Dictionary<string,object> obj,string name,int min,int max) {
        object item;
        return obj.TryGetValue(name,out item)&&item is int&&(int)item>=min&&(int)item<=max;
    }
    internal static bool ValidMode(Dictionary<string,object> obj) {
        if(obj==null || !Number(obj,"mode",1,64))return false;
        object revision;
        return obj.Count==1 || obj.Count==2 && obj.TryGetValue("revision",out revision) &&
            revision is string && Regex.IsMatch((string)revision,@"\A[0-9a-f]{32}\z");
    }
    internal static bool ValidInput(Dictionary<string,object> obj) {
        return obj!=null && obj.Count==6 && Number(obj,"monitor",1,999) && Number(obj,"x",0,65535) &&
            Number(obj,"y",0,65535) && Number(obj,"buttons",0,31) &&
            Number(obj,"wheelX",-4,4) && Number(obj,"wheelY",-4,4);
    }
    int Input(HttpListenerRequest req,HttpListenerResponse res) {
        var m=Read(req,1024);
        if(m!=null && m.Count==1 && m.ContainsKey("release") && object.Equals(m["release"],true)){
            NanoMonitorMouse.Release();return 200;
        }
        if(!ValidInput(m))return 400;
        if(!TidDisplays.FreeConsole()) return 409;
        string prior=displays.Revision;
        int active=displays.Mode;
        displays.Refresh();
        if(prior!=displays.Revision || active!=displays.Mode || active<1)return 409;
        int index=(int)m["monitor"];
        Rectangle b;
        if(index==999)b=displays.Items[active-1].Bounds;
        else {
            var screen=displays.Find(index);
            if(screen==null)return 404;
            b=screen.Bounds;
        }
        if(b.Width<1 || b.Height<1 || !TidDisplays.FreeConsole())return 409;
        try {
            NanoMonitorMouse.Report(b.Left,b.Top,b.Width,b.Height,(int)m["x"],(int)m["y"],
                (int)m["buttons"],(int)m["wheelX"],(int)m["wheelY"],req.Headers["X-TID-Verify-Pointer"]=="1");
        } catch {
            string reason=NanoMonitorMouse.PositionFailure;
            if(reason=="position-denied"||reason=="position-failed"||reason=="position-unverified"||reason=="position-changed")
                res.Headers["X-TID-Pointer"]=reason;
            return 503;
        }
        lastInput=Clock.ElapsedMilliseconds;
        return 200;
    }
    void Handle(HttpListenerContext ctx) {
        var req=ctx.Request;var res=ctx.Response;
        bool accepted=false;
        try {
            res.Headers["Cache-Control"]="no-store";
            if(!req.RemoteEndPoint.Address.Equals(peer)||!req.LocalEndPoint.Address.Equals(local)){res.StatusCode=403;return;}
            string path=req.Url.AbsolutePath;
            bool get=req.HttpMethod=="GET", post=req.HttpMethod=="POST";
            if(path=="/tid-host" && get && req.Url.Query=="") {
                string nonce=req.Headers["X-TID-Challenge"]??"";
                if(!Regex.IsMatch(nonce,@"\A[a-f0-9]{48}\z")){res.StatusCode=400;return;}
                if(displays.Host==""){res.StatusCode=403;return;}
                using(var mac=new HMACSHA256(key)) {
                    var proof=mac.ComputeHash(Encoding.ASCII.GetBytes(displays.Host+":"+nonce));
                    res.Headers["X-TID-Proof"]=BitConverter.ToString(proof).Replace("-","").ToLowerInvariant();
                }
                Write(res,Encoding.ASCII.GetBytes(displays.Host),"text/plain");return;
            }
            if(!Authorized(req.Headers["Authorization"],key)){res.StatusCode=403;return;}
            accepted=true;
            if(path=="/clipboard" && post && req.Url.Query==""){
                if(displays.Host=="" || !TidDisplays.FreeConsole()){res.StatusCode=403;return;}
                var codec=new JavaScriptSerializer{MaxJsonLength=TidClipboard.Wire,RecursionLimit=3};
                var result=TidClipboard.Dispatch(Read(req,TidClipboard.Wire,codec));
                Write(res,Utf8.GetBytes(codec.Serialize(result)),"application/json");
            } else if(path=="/topology" && req.Url.Query=="") {
                if(get)displays.Refresh();
                else if(post) {
                    var m=Read(req,128);
                    if(!ValidMode(m)){res.StatusCode=400;return;}
                    if(!TidDisplays.FreeConsole()){res.StatusCode=409;return;}
                    displays.Select((int)m["mode"],m.ContainsKey("revision")?(string)m["revision"]:null);
                } else {res.StatusCode=405;return;}
                var report=displays.Report();
                if(get && req.Headers["X-TID-Keyboard"]=="1"){
                    try {
                        var sample=TidKeyboard.Read();
                        if(sample!=null)((Dictionary<string,object>)report).Add("keyboard",sample);
                    } catch(ExternalException){} // Optional information, never a cached value.
                }
                Reply(res,report);
                if(get && Times[7]==0 && displays.Mode>0 && displays.Items.Count>0) {
                    Times[7]=Clock.ElapsedMilliseconds;
                    try {
                        var log=Path.Combine(Root,"TID-Monitor-Timing.csv");
                        if(!File.Exists(log)||(File.GetAttributes(log)&FileAttributes.ReparsePoint)==0)
                            File.WriteAllText(log,String.Join(",",Times));
                    }catch(IOException){}catch(UnauthorizedAccessException){}
                }
            } else if(path=="/input" && post && req.Url.Query==""){
                res.StatusCode=Input(req,res);
                if(res.StatusCode==200)Reply(res,new {ok=true});
            } else if(!get)res.StatusCode=405;
            else if(path=="/console" && req.Url.Query=="") Reply(res,new {state=TidConsole.State()});
            else if(path=="/list" && req.Url.Query==""){
                displays.Refresh();
                Reply(res,displays.Visible().Select(s=>new {id=Int32.Parse(Regex.Match(s.DeviceName,@"\d+$").Value),
                    width=s.Bounds.Width,height=s.Bounds.Height}).ToArray());
            } else if(path=="/frame"){
                if(!TidDisplays.FreeConsole()){res.StatusCode=409;return;}
                displays.Refresh();
                int index;
                var screen=Int32.TryParse(req.QueryString["monitor"],out index)?displays.Find(index):null;
                if(screen==null){res.StatusCode=404;return;}
                string revision=displays.Revision; int mode=displays.Mode;
                var jpeg=Capture(screen);
                displays.Refresh();
                if(!TidDisplays.FreeConsole() || revision!=displays.Revision || mode!=displays.Mode){
                    res.StatusCode=409;return;
                }
                Write(res,jpeg,"image/jpeg");
            } else res.StatusCode=404;
        } catch {try{res.StatusCode=503;}catch{}}
        finally {
            try {
                if(req.HttpMethod=="POST" && res.StatusCode!=200){
                    res.KeepAlive=false;
                    if(accepted)NanoMonitorMouse.Release();
                }
                res.Close();
            } catch {try{res.Abort();}catch{}}
        }
    }
    void Run(){
        using(var server=new HttpListener()){
            server.Prefixes.Add("http://"+local+":8765/");
            try{displays.Refresh();}catch{}
            Times[5]=Clock.ElapsedMilliseconds;
            server.Start();
            Times[6]=Clock.ElapsedMilliseconds;
            long last=Times[6];
            var pending=server.BeginGetContext(null,null);
            while(server.IsListening){
                long now=Clock.ElapsedMilliseconds;
                if(NanoMonitorMouse.HasButtons() && (now-lastInput>=1800 || TidConsole.State()!="unlocked"))
                    NanoMonitorMouse.Release();
                Application.DoEvents();
                TidClipboard.Expire();
                if(now-last>=1800){last=now;try{displays.Refresh();}catch{}}
                if(!pending.AsyncWaitHandle.WaitOne(8))continue;
                var ctx=server.EndGetContext(pending);
                pending.AsyncWaitHandle.Close();
                pending=server.BeginGetContext(null,null);
                Handle(ctx);
            }
        }
    }
    [STAThread] public static int Main(string[] args) {
        if(args.Length!=0 || !Environment.Is64BitProcess || !Environment.UserInteractive)return 20;
        try {
            if(!NanoMonitorMouse.TestGeometry())return 21;
            NanoMonitorDpi.SetProcessDpiAwarenessContext(new IntPtr(-4));
            string[] ips=ReadLocal("TID-Monitor.usb",256).Split(new[]{'\r','\n'},StringSplitOptions.RemoveEmptyEntries);
            if(ips.Length!=3 || (ips[2]!="selected" && ips[2]!="portable"))return 22;
            var addr=Private(ips[0]);var device=Private(ips[1]);
            if(addr.Equals(device) || ips[0].Substring(0,ips[0].LastIndexOf('.'))!=ips[1].Substring(0,ips[1].LastIndexOf('.')))return 23;
            Times[2]=Clock.ElapsedMilliseconds;
            var key=PairingKey();
            try {
                Times[3]=Clock.ElapsedMilliseconds;
                using(var live=new TidDisplays(Root,addr,ips[2]=="selected")) {
                    Times[4]=Clock.ElapsedMilliseconds;
                    new TidMonitorAgent(addr,device,key,live).Run();
                }
            } finally {Array.Clear(key,0,key.Length);}
            return 0;
        } catch {return 24;}
    }
}

