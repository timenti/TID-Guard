// Guard's web desktop: one explicit copy or paste, no synchronization daemon.
// No endpoint to fetch a pre-existing Windows clipboard or read file paths.
using System;
using System.IO;
using System.Threading;
using System.Text;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using System.Text.RegularExpressions;
using System.Drawing;
using System.Drawing.Imaging;
using System.Windows.Forms;

internal static class TidClipboard {
    internal const int Chunk=384*1024, Maximum=8*1024*1024, Wire=Chunk*4/3+1024;
    static readonly UTF8Encoding Utf8=new UTF8Encoding(false,true);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window,out uint process);
    [DllImport("user32.dll")] static extern IntPtr GetClipboardOwner();
    [DllImport("user32.dll")] static extern uint GetClipboardSequenceNumber();
    [DllImport("user32.dll")] static extern uint MsgWaitForMultipleObjectsEx(uint count,
        IntPtr handles,uint timeout,uint mask,uint flags);
    [DllImport("user32.dll",ExactSpelling=true)] static extern bool PeekMessageW(
        out NativeMessage message,IntPtr window,uint first,uint last,uint flags);
    [StructLayout(LayoutKind.Sequential)]
    struct NativeMessage {
        internal IntPtr hwnd;
        internal uint id;
        internal UIntPtr wParam;
        internal IntPtr lParam;
        internal uint time;
        internal int x,y;
        internal uint reserved;
    }

    // This STA can still own the preceding paste. EmptyClipboard on the
    // editor's thread can wait for WM_DESTROYCLIPBOARD on this one. Service
    // synchronous window messages only. Do not drain input or run a nested
    // application loop. The caller retains the original absolute deadline.
    internal static void WaitForCopy(uint ms) {
        const uint sent=0x40, available=4, failed=0xffffffff;
        uint rc=MsgWaitForMultipleObjectsEx(0,IntPtr.Zero,ms,sent,available);
        if(rc==failed)throw new IOException("Clipboard message wait failed");
        if(rc==0){
            NativeMessage unused;
            PeekMessageW(out unused,IntPtr.Zero,0,0,sent<<16);
        }
    }
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] static extern bool IsClipboardFormatAvailable(uint format);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern uint RegisterClipboardFormat(string name);
    [DllImport("user32.dll")] static extern bool OpenClipboard(IntPtr handle);
    [DllImport("user32.dll")] static extern bool CloseClipboard();
    [DllImport("user32.dll")] static extern IntPtr GetClipboardData(uint format);
    [DllImport("kernel32.dll")] static extern UIntPtr GlobalSize(IntPtr handle);
    [DllImport("kernel32.dll")] static extern IntPtr GlobalLock(IntPtr handle);
    [DllImport("kernel32.dll")] static extern bool GlobalUnlock(IntPtr handle);
    [StructLayout(LayoutKind.Explicit,Size=40)]
    struct Input {
        [FieldOffset(0)] public uint type;
        [FieldOffset(8)] public ushort vk;
        [FieldOffset(12)] public uint flags;
        public Input(int k,bool release):this(){type=1;vk=(ushort)k;flags=release?2u:0u;}
    }
    [DllImport("user32.dll")] static extern uint SendInput(uint count,Input[] events,int size);
    static readonly string[] Excluded={"ExcludeClipboardContentFromMonitorProcessing",
        "CanUploadToCloudClipboard","CanIncludeInClipboardHistory","Clipboard Viewer Ignore",
        "KeePassXC_SETTINGS","FileGroupDescriptor","FileGroupDescriptorW","FileContents","TID Guard import"};
    static bool PrivateFormat(){
        if(IsClipboardFormatAvailable(15))return true;
        foreach(string name in Excluded)if(IsClipboardFormatAvailable(RegisterClipboardFormat(name)))return true;
        return false;
    }
    sealed class Target {
        readonly IntPtr window=GetForegroundWindow(), focus;
        readonly uint process;
        public Target() {
            focus=TidKeyboard.Focused(window);
            GetWindowThreadProcessId(focus,out process);
        }
        public bool Active(){
            uint id;
            return window!=IntPtr.Zero && focus!=IntPtr.Zero && process!=0 &&
                GetForegroundWindow()==window && TidKeyboard.Focused(window)==focus &&
                GetWindowThreadProcessId(focus,out id)!=0 && id==process &&
                TidKeyboard.RegularDesktop() && TidDisplays.FreeConsole();
        }
        public bool OwnsNewCopy(uint before,uint current){
            uint owner;
            return NewSelection(before,current,process,
                GetWindowThreadProcessId(GetClipboardOwner(),out owner)==0?0:owner) && Active();
        }
        public bool Ready(){
            foreach(int k in new[]{0x10,0x11,0x12,0x5b,0x5c})if(GetAsyncKeyState(k)<0)return false;
            return Active();
        }
        public bool Chord(bool copy){
            if(!Ready())return false;
            int k=copy?0x43:0x56;
            var input=new[]{new Input(17,false),new Input(k,false),new Input(k,true),new Input(17,true)};
            int size=Marshal.SizeOf(typeof(Input));
            uint count=SendInput(4,input,size);
            if(count>0 && count<4)SendInput(2,new[]{input[2],input[3]},size);
            return count==4;
        }
    }
    internal static bool NewSelection(uint before,uint current,uint focus,uint owner) {
        return before!=0 && current!=0 && current!=before && focus!=0 && focus==owner;
    }
    internal static bool Png(byte[] b){
        if(b==null || b.Length<33 || b.Length>Maximum ||
           BitConverter.ToUInt64(b,0)!=0x0a1a0a0d474e5089UL || BitConverter.ToUInt32(b,8)!=0x0d000000 ||
           BitConverter.ToUInt32(b,12)!=0x52444849)return false;
        uint w=0,h=0;
        for(int i=0;i<4;i++){w=(w<<8)|b[16+i];h=(h<<8)|b[20+i];}
        return w>0 && h>0 && w<=8192 && h<=8192 && (long)w*h<=16777216;
    }
    internal static string Plain(byte[] b){
        if(b==null || b.Length<1 || b.Length>Maximum)throw new InvalidDataException();
        string s=Utf8.GetString(b);
        if(s.IndexOf('\0')>=0)throw new InvalidDataException();
        return s;
    }
    static byte[] Fresh(Target t,out string format) {
        format="text";
        uint before=GetClipboardSequenceNumber();
        if(before==0 || !t.Chord(true))return null;
        var sw=Stopwatch.StartNew();
        while(sw.ElapsedMilliseconds<650){
            WaitForCopy(9);
            if(!t.Active())return null;
            uint seq=GetClipboardSequenceNumber();
            if(seq==before)continue;
            if(!t.OwnsNewCopy(before,seq))return null;
            if(!OpenClipboard(IntPtr.Zero))continue;
            bool picture=false;
            try{
                if(PrivateFormat() || GetClipboardSequenceNumber()!=seq)return null;
                if(IsClipboardFormatAvailable(13)){
                    var block=GetClipboardData(13);
                    ulong size=GlobalSize(block).ToUInt64();
                    if(size<2 || size>Maximum*2+2)return null;
                    IntPtr p=GlobalLock(block);
                    if(p==IntPtr.Zero)return null;
                    try{
                        string s=Marshal.PtrToStringUni(p,(int)size/2);
                        int end=s.IndexOf('\0');
                        if(end<=0 || !t.OwnsNewCopy(before,GetClipboardSequenceNumber()) || PrivateFormat())return null;
                        byte[] b=Utf8.GetBytes(s.Substring(0,end));
                        return b.Length<=Maximum ? b : null;
                    } finally {GlobalUnlock(block);}
                }
                picture=IsClipboardFormatAvailable(2);
                if(picture){
                    var handle=GetClipboardData(2);
                    if(handle==IntPtr.Zero || !t.OwnsNewCopy(before,GetClipboardSequenceNumber()) || PrivateFormat())return null;
                    using(var image=Image.FromHbitmap(handle))
                    using(var stream=new MemoryStream()){
                        if(image.Width>8192 || image.Height>8192 || (long)image.Width*image.Height>16777216)return null;
                        image.Save(stream,ImageFormat.Png);
                        if(stream.Length>Maximum)return null;
                        format="png";return stream.ToArray();
                    }
                }
            } finally { CloseClipboard(); }
        }
        return null;
    }
    static bool Paste(Target t,uint expected,string format,byte[] b){
        var data=new DataObject();
        Bitmap bitmap=null;
        try {
            if(format=="text")data.SetText(Plain(b),TextDataFormat.UnicodeText);
            else {
                if(!Png(b))return false;
                using(var stream=new MemoryStream(b))
                using(var image=Image.FromStream(stream,true,true)){
                    if(image.RawFormat.Guid!=ImageFormat.Png.Guid || (long)image.Width*image.Height>16777216)return false;
                    bitmap=new Bitmap(image);
                    data.SetImage(bitmap);
                }
            }
            data.SetData("ExcludeClipboardContentFromMonitorProcessing",false,new MemoryStream(new byte[4]));
            data.SetData("TID Guard import",false,new MemoryStream(new byte[4]));
            if(!t.Ready() || expected==0 || GetClipboardSequenceNumber()!=expected)return false;
            Clipboard.SetDataObject(data,true,2,12);
            uint saved=GetClipboardSequenceNumber();
            return saved!=0 && saved!=expected && IsClipboardFormatAvailable(RegisterClipboardFormat("TID Guard import"))
                && saved==GetClipboardSequenceNumber() && t.Chord(false);
        } finally { if(bitmap!=null)bitmap.Dispose(); }
    }
    // Single active transfer, bound to this Guard channel and request ID. Never persisted.
    sealed class Transfer {
        public string id,format,op;
        public int offset,total;
        public Target target;
        public byte[] bytes;
        public uint sequence;
        public Stopwatch age=Stopwatch.StartNew();
    }
    static Transfer pending;
    static void Clear(){
        var x=pending;pending=null;
        if(x!=null && x.bytes!=null)Array.Clear(x.bytes,0,x.bytes.Length);
    }
    internal static void Expire(){
        if(pending!=null && pending.age.ElapsedMilliseconds>15000)Clear();
    }
    static string Str(Dictionary<string,object> m,string key){
        object v;
        return m.TryGetValue(key,out v)?v as string:null;
    }
    static object Refused(){return new {ok=false};}
    internal static object Dispatch(Dictionary<string,object> m){
        Expire();
        if(m==null || !Regex.IsMatch(Str(m,"id")??"",@"\A[a-f0-9]{64}\z")
            || !TidMonitorAgent.Number(m,"offset",0,Maximum-1))return Refused();
        var id=Str(m,"id");var op=Str(m,"op");int offset=(int)m["offset"];
        bool copy=op=="copy";
        if(copy ? m.Count!=3 : op!="paste" || m.Count!=6 || !TidMonitorAgent.Number(m,"total",1,Maximum)
            || (Str(m,"format")!="text" && Str(m,"format")!="png") || Str(m,"data")==null)return Refused();
        try{
            if(offset==0){
                Clear();
                var target=new Target();
                for(int i=0;i<8 && !target.Ready();i++)Thread.Sleep(10);
                if(!target.Ready())return Refused();
                var t=new Transfer{id=id,op=op,target=target,sequence=GetClipboardSequenceNumber()};
                if(copy){
                    t.bytes=Fresh(target,out t.format);
                    if(t.bytes==null || !target.Active())return Refused();
                    t.total=t.bytes.Length;
                }else {
                    t.total=(int)m["total"];t.format=Str(m,"format");
                    t.bytes=new byte[t.total];
                }
                pending=t;
            }
            var x=pending;
            if(x==null || x.id!=id || x.op!=op || x.offset!=offset || !x.target.Active())return Refused();
            int size=Math.Min(Chunk,x.total-offset);
            string body="";
            if(copy)body=Convert.ToBase64String(x.bytes,offset,size);
            else {
                if((int)m["total"]!=x.total || Str(m,"format")!=x.format)return Refused();
                var part=Convert.FromBase64String(Str(m,"data"));
                if(part.Length!=size)return Refused();
                Buffer.BlockCopy(part,0,x.bytes,offset,size);
            }
            x.offset+=size;
            if(x.offset==x.total){
                bool ok=copy || Paste(x.target,x.sequence,x.format,x.bytes);
                Clear();
                if(!ok)return Refused();
            }
            return new {ok=true,format=x.format,total=x.total,next=x.offset,data=body};
        }catch(Exception){Clear();return Refused();}
    }
}
