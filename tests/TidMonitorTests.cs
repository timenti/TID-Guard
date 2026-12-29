using System;
using System.IO;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Text;
using System.Runtime.InteropServices;
using System.Diagnostics;
using System.Threading;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using M=TidMonitorAgent;
using D=TidDisplays;
using L=NanoKvmDisplayLayout;

static class TidMonitorTests {
    static int checks;
    static void Check(bool yes,string msg) {
        if(!yes)throw new Exception(msg);
        checks++;
    }
    static void Reject(Action run,string label){
        bool failed=false;
        try{run();}catch {failed=true;}
        Check(failed,label);
    }
    static L.Screen Screen(string name,string source,bool output=false) {
        return new L.Screen {Name=name, DevicePath="path-"+name, DesktopSource=source, IsNanoKvm=output};
    }
    static L.Layout Data(bool mirror) {
        var l=new L.Layout {Paths=new L.DisplayPath[3],Modes=new L.Mode[3]};
        for(int i=0;i<3;i++){
            int a=mirror && i==2?1:i;
            l.Paths[i].source.mode=(uint)a;l.Paths[i].target.rotation=i==0?2:1;
            l.Modes[i].type=1;l.Modes[i].sourceX=(a-1)*1080;l.Modes[i].sourceWidth=1920;l.Modes[i].sourceHeight=1080;
        }
        return l;
    }
    // Two fixture threads, one message-only window. No system clipboard,
    // desktop capture or generated keystrokes in this regression test.
    sealed class Owner : NativeWindow, IDisposable {
        const int Request=0x8001, Queued=0x8002;
        public int requests, queued;
        [DllImport("user32.dll")] static extern IntPtr SendMessageTimeoutW(IntPtr window,
            int message,IntPtr wp,IntPtr lp,uint flags,uint timeout,out IntPtr result);
        [DllImport("user32.dll")] static extern bool PostMessageW(IntPtr window,int message,IntPtr wp,IntPtr lp);
        public Owner() {
            CreateHandle(new CreateParams{Parent=new IntPtr(-3)});
        }
        protected override void WndProc(ref Message m){
            if(m.Msg==Request){requests++;m.Result=new IntPtr(42);return;}
            if(m.Msg==Queued){queued++;return;}
            base.WndProc(ref m);
        }
        public void Dispose(){DestroyHandle();}
        public void CheckWait(){
            var window=Handle;
            Check(PostMessageW(window,Queued,IntPtr.Zero,IntPtr.Zero),"post");
            IntPtr ack=IntPtr.Zero;
            var thread=new Thread(new ThreadStart(delegate {
                IntPtr value;
                if(SendMessageTimeoutW(window,Request,IntPtr.Zero,IntPtr.Zero,2,900,out value)!=IntPtr.Zero)
                    ack=value;
            }));
            thread.Start();
            var watch=Stopwatch.StartNew();
            while(thread.IsAlive && watch.ElapsedMilliseconds<650)TidClipboard.WaitForCopy(9);
            Check(thread.Join(1000) && requests==1 && ack.ToInt64()==42 && watch.ElapsedMilliseconds<650,"owner response");
            Check(queued==0,"queued message must not run");
            Application.DoEvents();
            Check(queued==1,"queued message not consumed by copy");
        }
    }
    [STAThread]
    static void Main(){
        using(var window=new Owner())window.CheckWait();
        Check(TidClipboard.NewSelection(1,2,52,52),"fresh");
        Check(!TidClipboard.NewSelection(1,1,52,52),"unchanged");
        Check(!TidClipboard.NewSelection(2,3,52,53),"other process");
        Check(!TidClipboard.NewSelection(0,3,52,52),"unknown source");
        Check(!TidClipboard.NewSelection(2,3,0,0),"unknown owner");
        const string clip="Привет\r\nZ13 😃";
        Check(TidClipboard.Plain(System.Text.Encoding.UTF8.GetBytes(clip))==clip,"unicode");
        Reject(()=>TidClipboard.Plain(new byte[]{1,0,2}),"nul");
        Reject(()=>TidClipboard.Plain(new byte[]{255}),"utf8");
        Reject(()=>TidClipboard.Plain(new byte[TidClipboard.Maximum+1]),"overflow");
        using(var bmp=new System.Drawing.Bitmap(12,18))
        using(var mem=new System.IO.MemoryStream()){
            bmp.Save(mem,System.Drawing.Imaging.ImageFormat.Png);
            byte[] png=mem.ToArray();
            Check(TidClipboard.Png(png),"real PNG");
            png[16]=1; Check(!TidClipboard.Png(png),"too wide");
            png[0]=0; Check(!TidClipboard.Png(png),"invalid png");
        }
        var kb=TidKeyboard.Pack(0x04090409,1,-32768,-32767);
        Check(kb.Count==4 && (string)kb["layout"]=="04090409","keyboard shape");
        Check((bool)kb["capsLock"] && !(bool)kb["numLock"] && (bool)kb["scrollLock"],"toggle mask");
        Check(TidKeyboard.Pack(0,0,0,0)==null,"no locale");
        Check((string)TidKeyboard.Pack(0xf0020419,0,0,0)["layout"]=="f0020419","nondefault hkl");
        var secret=Encoding.ASCII.GetBytes(new string('t',40));
        var text="Bearer "+Encoding.ASCII.GetString(secret);
        Check(M.Authorized(text,secret),"auth");
        foreach(var bad in new[]{null,"","bearer "+text.Substring(7),text+"x",text.Substring(0,text.Length-1)+"x"})
            Check(!M.Authorized(bad,secret),"invalid key");
        Check(M.Private("169.254.10.2").Equals(IPAddress.Parse("169.254.10.2")),"usb");
        foreach(var ip in new[]{"0.0.0.0","127.0.0.1","127.1","::1","10.1","8.8.8.8","172.32.0.2","192.168.10.255"})
            Reject(()=>M.Private(ip),"bad address");
        var mode=new Dictionary<string,object>{{"mode",2},{"revision",new string('a',32)}};
        Check(M.ValidMode(mode),"mode");
        mode["revision"]="";Check(!M.ValidMode(mode),"invalid revision");
        mode.Remove("revision");mode.Add("extra",1);Check(!M.ValidMode(mode),"extra");
        var input=new Dictionary<string,object>{{"monitor",999},{"x",0},{"y",65535},{"buttons",0},{"wheelX",0},{"wheelY",0}};
        Check(M.ValidInput(input)&&NanoMonitorMouse.TestGeometry(),"mouse");
        foreach(var x in new object[]{-1,65536,1.5,true,"1",null}){input["x"]=x;Check(!M.ValidInput(input),"input");}
        var d=new[]{Screen("left","1"),Screen("main","2"),Screen("KVM","2",true)};
        string mon=TidSelection.Id("path-main"),left=TidSelection.Id("path-left");
        var p=TidSelection.Parse("{\"schema\":1,\"mirror\":true,\"monitors\":[\""+left+"\",\""+mon+"\"]}");
        Check(p.Mirror&&p.Allowed.Count==2,"policy");
        foreach(string json in new[]{"","[]","{}","{\"schema\":1,\"monitors\":null}","{\"schema\":1,\"monitors\":[true]}","{\"schema\":1,\"monitors\":[\"*\"]}"})
            Reject(()=>TidSelection.Parse(json),"invalid selection");
        Check(D.Output(d,"")==2 && D.Output(d,"path-KVM")==2,"output");
        Check(D.Output(d,"path-left")==-1,"ambiguous");
        d[0].IsNanoKvm=true;Check(D.Output(d,"")==-1,"two outputs");d[0].IsNanoKvm=false;
        var l=Data(true);
        var entries=D.Describe(l,d,2,p);
        Check(entries.Count==2 && entries[1].Mirrored && entries[0].Rotation==90 && entries[0].Bounds.Width==1080,"clone");
        using(var model=new D("",null,true)) {
            model.Publish(entries,p);
            string revision=model.Revision;
            Check(model.Mode==2 && model.Reason=="mirrored","mode");
            model.Publish(D.Describe(l,d,2,p),p);
            Check(revision==model.Revision,"stable");
            p.Allowed.Remove(left);
            model.Publish(D.Describe(l,d,2,p),p);
            Check(model.Items.Count==1 && model.Mode==1 && model.Revision!=revision,"revocation");
            p.Allowed.Remove(mon);
            model.Publish(D.Describe(l,d,2,p),p);
            Check(model.Mode==0 && model.Items.Count==0,"deny");
            p.Allowed.Add(mon);p.Mirror=false;
            Check(D.Describe(l,d,2,p).Count==0,"duplicate unresolved");
            d[2].DesktopSource="3";l=Data(false);
            model.Publish(D.Describe(l,d,2,p),p);
            Check(model.Mode==2 && model.Items.Count==2 && model.Items[1].Hdmi,"extend");
            var output=new JavaScriptSerializer().Serialize(model.Report());
            Check(output.Contains("\"mode\":2") && !output.Contains("path-") && !output.Contains("left"),"minimal");
            l.Paths[2].source.mode=999;
            Reject(()=>D.Describe(l,d,2,p),"out of range");
        }
        Console.WriteLine("OK "+checks+" checks");
    }
}

