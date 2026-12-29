// Visible, per-user Explorer client. The private key stays in the Windows platform provider.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Pipes;
using System.Security.Principal;
using System.Security.AccessControl;
using System.Drawing.Drawing2D;
using System.Reflection;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;
using System.Runtime.InteropServices;


#if TID_HOST
[assembly: AssemblyTitle("TID Host")]
[assembly: AssemblyVersion("0.8.4.0")]
#else
[assembly: AssemblyTitle("Tid Drive")]
[assembly: AssemblyVersion("0.8.4.0")]
[assembly: AssemblyFileVersion("0.8.4.5")]

// A resume can start one fresh attested mount. Never replay a file operation.
sealed class DriveWake {
    bool locked, sleeping;
    int failures;
    // Retry only the passive heartbeat. Mount requests and file writes never enter this path.
    public static async Task<T> ReadHeartbeat<T>(Func<Task<T>> read,Func<bool> current,
        Func<CancellationToken,Task> wait,CancellationToken cancel) where T:class {
        cancel.ThrowIfCancellationRequested();
        if(!current())return null;
        try {
            T answer=await read();
            cancel.ThrowIfCancellationRequested();
            if(answer!=null)return current()?answer:null;
        } catch(HttpRequestException){} catch(TaskCanceledException){}
        cancel.ThrowIfCancellationRequested();
        if(!current())return null;
        await wait(cancel);
        cancel.ThrowIfCancellationRequested();
        if(!current())return null;
        T second=await read();
        cancel.ThrowIfCancellationRequested();
        return current()?second:null;
    }
    public int RetryDelay(){
        Pending=true;
        if(failures<4)failures++;
        return failures==1?5000:failures==2?15000:failures==3?30000:60000;
    }
    public void ResetDelay(){failures=0;}
    public static string ActionFor(bool background,bool fresh,bool remembered,bool pending){
        if(background && (fresh || !remembered || pending))return null;
        return !fresh && remembered?"restore":"open";
    }
    public bool Pending { get; private set; }
    public bool Awake { get {return !locked && !sleeping;} }
    public void Pause(bool sleep,bool mounted,bool enabled) {
        if(sleep)sleeping=true;else locked=true;
        Pending=enabled && (Pending || mounted);
    }
    public void Wake(bool unlocked) {
        // Session and power notifications can arrive in either order, or twice.
        if(unlocked)locked=false;
        else sleeping=false;
    }
    public void Cancel(){Pending=false;}
    public bool Take(bool enabled,bool busy) {
        if(!enabled)Cancel();
        if(!Awake || busy || !Pending)return false;
        Cancel();return true;
    }
}

// Shared by the window and the tray. Formatting has no registry, network or disk side effects.
static class DrivePresentation {
    public static string Snapshot(string mapped,string next,bool running,bool visible,bool tray,bool bound,
        bool pending,DateTimeOffset? success){
        Func<string,string> letter=v=>v!=null && v.Length==2 && v[0]>='A' && v[0]<='Z' && v[1]==':'?v:"-";
        return "letter="+letter(mapped)+" free="+letter(next)+" worker="+(running?1:0)+
            " visible="+(visible?1:0)+" tray="+(tray?1:0)+" bound="+(bound?1:0)+" waiting="+(pending?1:0)+
            " mountedUtc="+(success.HasValue?success.Value.UtcDateTime.ToString("yyyy-MM-ddTHH:mm:ssZ",System.Globalization.CultureInfo.InvariantCulture):"-");
    }
    public static string FreeLetter(IEnumerable<string> names) {
        var used=new HashSet<string>(names.Select(n=>n.TrimEnd('\\')),StringComparer.OrdinalIgnoreCase);
        return "KZYXWVUTSRQPONML".Select(c=>c+":").FirstOrDefault(n=>!used.Contains(n));
    }
    public static string Diagnostic(bool pending,bool confirmed,bool verified,bool driver,bool component,
        string mounted,bool mapped,string next,long elapsed,out string icon) {
        icon="failed";
        if(pending){icon="pending";return "Запрос ждёт решения на KVM";}
        if(!confirmed)return "Проверьте режим доступа на KVM";
        if(!verified)return "На KVM требуется подтверждение TPM";
        if(!driver)return "Guard на связи. Не найден драйвер WinFsp";
        if(!component)return "Guard на связи. Нет компонента диска";
        if(mapped && mounted==null)return "Диск недоступен в Windows";
        if(mounted==null && next==null)return "Нет свободной буквы для диска.";
        icon=mounted==null?"offlineDisk":"ok";
        return (mounted==null?"Диск отключён":"Диск "+mounted+" подключён")+" · TPM проверен · "+elapsed+" мс";
    }
    public static string TrayState(string mapped,bool mounted,bool active,bool pending,bool checking,
        bool known,string previous){
        if(mapped!=null)return "Диск "+mapped+(mounted?" подключён":" недоступен");
        if(checking)return "Проверка связи…";
        if(active)return "Подключение…";
        if(pending)return "Ожидание восстановления";
        if(!known)return "Нужна привязка";
        return String.IsNullOrWhiteSpace(previous)?"Диск отключён":previous;
    }
    public static string Short(string text,int limit) {
        text=text.Replace('\r',' ').Replace('\n',' ').Trim();
        if(text.Length<=limit)return text;
        int cut=limit-1;
        if(Char.IsHighSurrogate(text[cut-1]))cut--;
        return text.Substring(0,cut)+"…";
    }
    public static string Summary(string status,string host,int limit) {
        string target=String.IsNullOrEmpty(host)?"Tid Drive":host.Replace("&","&&");
        return Short(status+"  ·  "+target,limit);
    }
    public static bool Enabled(int index,object value,string target) {
        if(index==2)return String.Equals(value as string,"\""+target+"\" --tray",StringComparison.OrdinalIgnoreCase);
        return index==3 && Object.Equals(value,1);
    }
}

sealed class TIDDrive : Form {
    public sealed class Profile {
        public string id, endpoint, region, mode;
    }
    #pragma warning disable 0649 // Filled by JavaScriptSerializer
    sealed class Invitation {
        public string id, endpoint, region, mode, ticket;
    }
    sealed class Reply {
        public string code, mode, access, secret;
        public long expires;
        public string[] rights;
        public int revision;
        public string outcome;
        public bool wait,expired,pending,tpm_required,tpm_verified,tpm_candidate,remembered,renew;
        public string challenge,salt,credential;
        public bool ek_required,ek_verified,ek_alias,ek_chain;
        public long approval_until,server_time;
    }
    #pragma warning restore 0649
    static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"TID Guard","Remote");
    static readonly string FileName = Path.Combine(Root, "device.dpapi");
    static readonly string LogPath=Path.Combine(Root,"connections.log");
    // Only fixed event names. No network responses, account data, paths or exceptions.
    enum DriveEvent {
        Started, Quit, Sleep, Resume, Locked, Unlocked, SessionEnded, ManualStop,
        SilentRestore, RetryScheduled, Renewed, TrustRequired, TrayReady, AutoDisabled, ProfileMissing,
        WakeQueued, WakeSkipped, RetryStatus, RequestStarted, WakeRequest, WaitingForApproval,
        Mounted, Disconnected, WorkerExited, DriveMissing, HeartbeatRetry, ApprovalRequired,
        RequestTimeout, NoResponse, CheckFailed, GuardOnlineDiskOff, GuardOnlineDiskOn,
        ApprovalExpired, TpmFailed, RequestFailed, WorkerStartFailed
    }
    static void Record(DriveEvent entry,string facts="") {
        try {
            if(!Directory.Exists(Root))return;
            var file=new FileInfo(LogPath);
            if(file.Exists && file.Length>=131072){
                if(File.Exists(LogPath+".1"))File.Replace(LogPath,LogPath+".1",null);
                else File.Move(LogPath,LogPath+".1");
            }
            File.AppendAllText(LogPath,DateTimeOffset.Now.ToString("yyyy-MM-dd HH:mm:ss zzz")+"  "+
                Application.ProductVersion+"  "+entry+(facts.Length==0?"":"  "+facts)+Environment.NewLine,Encoding.UTF8);
        }catch(IOException){}catch(UnauthorizedAccessException){}
    }
    static readonly CngProvider Platform = new CngProvider("Microsoft Platform Crypto Provider");
    static readonly HttpClient Http = new HttpClient(new HttpClientHandler {AllowAutoRedirect=false,UseCookies=false}) {
        Timeout=TimeSpan.FromSeconds(10)
    };
    static JavaScriptSerializer Json { get {return new JavaScriptSerializer {MaxJsonLength=8192};} }
    static string RandomId() {return Guid.NewGuid().ToString("N");}
    static void Save(Profile p) {
        byte[] raw = Encoding.UTF8.GetBytes(Json.Serialize(p));
        string tmp=FileName+"."+RandomId();
        File.WriteAllBytes(tmp,ProtectedData.Protect(raw,null,DataProtectionScope.CurrentUser));
        if (File.Exists(FileName)) File.Replace(tmp,FileName,null);
        else File.Move(tmp,FileName);
    }
    static Profile LoadProfile() {
        byte[] raw=ProtectedData.Unprotect(File.ReadAllBytes(FileName),null,DataProtectionScope.CurrentUser);
        return Json.Deserialize<Profile>(Encoding.UTF8.GetString(raw));
    }
    static async Task<Reply> Request(Profile p,string action,string mount,string ticket=null,string proposed=null,string[] rights=null,int revision=0,Dictionary<string,string> evidence=null,string[] certs=null) {
        long stamp=DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        string nonce=RandomId();
        string message=String.Join("|","TID1",action,p.id,mount,nonce,stamp.ToString(),p.mode);
        var body=new Dictionary<string,object> {
            {"id",p.id},{"stamp",stamp},{"action",action},{"mode",p.mode},{"nonce",nonce},{"mount",mount}
        };
        if(evidence!=null)foreach(var pair in evidence)body.Add(pair.Key,pair.Value);
        if(certs!=null)body.Add("certs",certs);
        if(action=="ek_begin"||action=="ek_finish"){
            var parts=action=="ek_begin"?new[]{evidence["ak"]}.Concat(certs).ToArray():
                new[]{evidence["ak"],evidence["subject"],evidence["signed"],evidence["signature"]};
            using(var hash=SHA256.Create()){
                var digest=hash.ComputeHash(Encoding.ASCII.GetBytes(String.Join("|",parts)));
                message+="|"+BitConverter.ToString(digest).Replace("-","").ToLowerInvariant();
            }
        }
        if(action=="settings"){
            body["mode"]=proposed;body["rights"]=rights;body["revision"]=revision;
            message=String.Join("|","TID1",action,p.id,mount,nonce,stamp.ToString(),proposed,revision.ToString(),
                String.Join(",",rights.Distinct().OrderBy(x=>x,StringComparer.Ordinal)));
        }
        using (var key=CngKey.Open("TID-"+p.id,Platform))
        using (var rsa=new RSACng(key)) {
            body["proof"]=Convert.ToBase64String(rsa.SignData(Encoding.ASCII.GetBytes(message), HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1));
            if (action=="pair") {
                body["ticket"]=ticket;
                body["key"]=Convert.ToBase64String(rsa.ExportParameters(false).Modulus);
            }
        }
        using (var content=new StringContent(Json.Serialize(body),Encoding.UTF8,"application/json"))
        using (var result=await Http.PostAsync(p.endpoint+"/tid/device",content).ConfigureAwait(false)) {
            if ((int)result.StatusCode>=500 && (int)result.StatusCode!=501)throw new HttpRequestException();
            if (!result.IsSuccessStatusCode) throw new InvalidOperationException("Guard отклонил запрос. Проверьте права и время на устройстве.");
            return Json.Deserialize<Reply>(await result.Content.ReadAsStringAsync().ConfigureAwait(false));
        }
    }
    [DllImport("ncrypt.dll",CharSet=CharSet.Unicode)]
    static extern int NCryptGetProperty(SafeNCryptHandle key,string name,byte[] buf,int max,out int len,int flags);
    [DllImport("ncrypt.dll")]
    static extern int NCryptCreateClaim(SafeNCryptKeyHandle subject,SafeNCryptKeyHandle authority,int type,ref Desc d,byte[] buf,int max,out int len,int flags);
    [StructLayout(LayoutKind.Sequential)]struct Desc {public int version,count; public IntPtr buffers;}
    [StructLayout(LayoutKind.Sequential)]struct Buffer {public int size,kind; public IntPtr data;}
    static void Check(int code){if(code!=0)throw new CryptographicException(code);}
    static byte[] Prop(SafeNCryptHandle h,string name){
        var b=new byte[8192];int n;Check(NCryptGetProperty(h,name,b,b.Length,out n,0));
        return b.Take(n).ToArray();
    }
    static byte[] Cert(SafeNCryptKeyHandle s,SafeNCryptKeyHandle a,byte[] nonce,int type) {
        var mem=Marshal.AllocHGlobal(Marshal.SizeOf(typeof(Buffer)));
        var pin=GCHandle.Alloc(nonce,GCHandleType.Pinned);
        try {
            var b=new Buffer{size=nonce.Length,kind=49,data=pin.AddrOfPinnedObject()};
            Marshal.StructureToPtr(b,mem,false);var d=new Desc{count=1,buffers=mem};
            int n;var bytes=new byte[16384];Check(NCryptCreateClaim(s,a,type,ref d,bytes,bytes.Length,out n,0));return bytes.Take(n).ToArray();
        }finally{pin.Free();Marshal.FreeHGlobal(mem);}
    }

    static byte[] Sub(byte[] b,int at,int n){
        if(at<0||n<=0||n>b.Length-at)throw new CryptographicException();
        return b.Skip(at).Take(n).ToArray();
    }
    static int U16(byte[] b,int i){return (b[i]<<8)|b[i+1];}
    static byte[] Area(byte[] b,int i){return Sub(b,i+2,U16(b,i));}
    static byte[] Ek(SafeNCryptProviderHandle p){
        byte[] b=Prop(p,"PCP_EKPUB");
        if(b.Length!=283||BitConverter.ToInt32(b,0)!=0x31415352||BitConverter.ToInt32(b,4)!=2048||BitConverter.ToInt32(b,8)!=3||BitConverter.ToInt32(b,12)!=256||b[24]!=1||b[25]!=0||b[26]!=1)throw new CryptographicException();
        return Sub(b,27,256);
    }
    static byte[][] Evidence(SafeNCryptKeyHandle s,SafeNCryptKeyHandle a,byte[] challenge){
        var b=Cert(s,a,challenge,2);
        try{
            int k=BitConverter.ToInt32(b,12);
            if(k!=28||BitConverter.ToInt32(b,0)!=0x5453414b||BitConverter.ToInt32(b,k)!=0x5344414b||
               BitConverter.ToInt32(b,k+4)!=2||BitConverter.ToInt32(b,k+8)!=24||
               BitConverter.ToInt32(b,k+12)!=173||BitConverter.ToInt32(b,k+16)!=256)throw new CryptographicException();
            int pos=k+24,blob=pos+173+256;
            if(BitConverter.ToInt32(b,blob)!=0x4d504350)throw new CryptographicException();
            int h=BitConverter.ToInt32(b,blob+4);
            if(h<48||h>96)throw new CryptographicException();
            var pub=Area(b,blob+h);
            if(pub.Length>320||pub.Length+2!=BitConverter.ToInt32(b,blob+16))throw new CryptographicException();
            return new[]{pub,Sub(b,pos,173),Sub(b,pos+173,256)};
        }finally{Array.Clear(b,0,b.Length);}
    }

    // Restricted RSA/SHA-256 AK. Never substitute a software provider on failure.
    static CngKey Authority(string id,bool create){
        string name="TID-AK2-"+id;
        if(!create||CngKey.Exists(name,Platform))return CngKey.Open(name,Platform);
        var c=new CngKeyCreationParameters{Provider=Platform,ExportPolicy=CngExportPolicies.None};
        c.Parameters.Add(new CngProperty("Length",BitConverter.GetBytes(2048),CngPropertyOptions.None));
        c.Parameters.Add(new CngProperty("PCP_KEY_USAGE_POLICY",BitConverter.GetBytes(8),CngPropertyOptions.None));
        c.Parameters.Add(new CngProperty("PCP_RSA_SCHEME_HASH_ALG",BitConverter.GetBytes(11),CngPropertyOptions.None));
        return CngKey.Create(CngAlgorithm.Rsa,name,c);
    }
    static async Task<Tuple<Dictionary<string,string>,string>> Claim(Profile p,byte[] nonce,bool create){
        string pin=null;
        var evidence=await Task.Run(delegate{
            using(var key=CngKey.Open("TID-"+p.id,Platform))
            using(var ak=Authority(p.id,create))
            using(var a=ak.Handle)using(var s=key.Handle)
            using(var rsa=new RSACng(key))using(var sha=SHA256.Create()){
                var area=Area(Prop(a,"PCP_TPM12_IDBINDING"),0);
                var proof=Evidence(s,a,nonce);
                var data=Encoding.ASCII.GetBytes("TID-PIN1|"+p.id).Concat(rsa.ExportParameters(false).Modulus).Concat(area).ToArray();
                pin=BitConverter.ToString(sha.ComputeHash(data)).Replace("-","").ToLowerInvariant();
                return new Dictionary<string,string>{
                    {"ak",Convert.ToBase64String(area)},{"subject",Convert.ToBase64String(proof[0])},
                    {"signed",Convert.ToBase64String(proof[1])},{"signature",Convert.ToBase64String(proof[2])}
                };
            }
        }).ConfigureAwait(false);
        return Tuple.Create(evidence,pin);
    }
    static byte[] HashText(string input){
        using(var sha=SHA256.Create())return sha.ComputeHash(Encoding.ASCII.GetBytes(input));
    }
    static async Task<Reply> PairProof(Profile p,string mount,string ticket){
        byte[] nonce=HashText("TID-PAIR2|"+p.id+"|"+mount+"|"+ticket);
        var claim=await Claim(p,nonce,true).ConfigureAwait(false);
        var reply=await Request(p,"pair",mount,ticket,evidence:claim.Item1).ConfigureAwait(false);
        if(!Regex.IsMatch(reply.salt??"","^[0-9a-f]{32}$"))
            throw new InvalidOperationException("Обновите службу S3 на KVM.");
        if(!reply.ek_required)throw new InvalidOperationException("Обновите KVM для проверки TPM.");
        var proof=await Factory(p,mount).ConfigureAwait(false);
        reply.approval_until=proof.approval_until;
        reply.server_time=proof.server_time;
        if(reply.approval_until<=reply.server_time)throw new CryptographicException();
        var h=HashText("TID-CHECK2|"+claim.Item2+"|"+reply.salt);
        uint value=((uint)h[0]<<24)|((uint)h[1]<<16)|((uint)h[2]<<8)|h[3];
        reply.code=(value%1000000).ToString("D6",System.Globalization.CultureInfo.InvariantCulture);
        return reply;
    }
    static void DropAuthority(string id){
        try{
            if(CngKey.Exists("TID-AK2-"+id,Platform))using(var ak=Authority(id,false))ak.Delete();
        }catch(CryptographicException){}
    }
    static async Task<string> Attest(Profile p,string mount,bool enroll){
        // A pre-upgrade local profile may still say auto or hello. Only confirm
        // is accepted for TPM and a probe must not rewrite the saved profile.
        p=new Profile{id=p.id,endpoint=p.endpoint,region=p.region,mode="confirm"};
        var response=await Request(p,"challenge",mount).ConfigureAwait(false);
        var nonce=Convert.FromBase64String(response.challenge);
        if(nonce.Length!=32||(!enroll&&!response.tpm_required))throw new CryptographicException();
        var claim=await Claim(p,nonce,enroll&&!response.tpm_required).ConfigureAwait(false);
        var evidence=claim.Item1;
        string pin=claim.Item2;
        var verdict=await Request(p,"attest",mount,evidence:evidence).ConfigureAwait(false);
        if(verdict.tpm_required&&verdict.tpm_verified)return "TPM verified";
        if(enroll&&verdict.tpm_candidate&&!verdict.tpm_required)return pin;
        throw new CryptographicException();
    }
    [DllImport("ncrypt.dll",CharSet=CharSet.Unicode)]
    static extern int NCryptSetProperty(SafeNCryptKeyHandle key,string name,byte[] buf,int len,int flags);
    [DllImport("crypt32.dll")]
    static extern bool CertCloseStore(IntPtr store,int flags);

    // EK certificates are used only for activation. Never log persistent EK identifiers.
    static string[] EkCertificates(SafeNCryptProviderHandle provider,string name,int count){
        int n;
        var ptr=new byte[IntPtr.Size];
        Check(NCryptGetProperty(provider,name,ptr,ptr.Length,out n,0));
        if(n!=8)throw new CryptographicException();
        var handle=new IntPtr(BitConverter.ToInt64(ptr,0));
        if(handle==IntPtr.Zero)throw new CryptographicException();
        try{
            using(var store=new System.Security.Cryptography.X509Certificates.X509Store(handle)){
                var all=store.Certificates;
                if(all.Count!=count)throw new CryptographicException();
                return all.Cast<System.Security.Cryptography.X509Certificates.X509Certificate2>()
                          .Select(c=>Convert.ToBase64String(c.RawData)).ToArray();
            }
        }finally{CertCloseStore(handle,0);}
    }

    // Only ActivateCredential runs elevated. No profile, network, arbitrary keys,
    // paths or command execution in the helper. Return only the bound digest.
    static byte[] LocalActivation(string id,string mount,byte[] blob){
        if(!Regex.IsMatch(id+mount,@"\A[a-f0-9]{64}\z")||id.Length!=32||blob.Length!=328)
            throw new CryptographicException();
        using(var ak=Authority(id,false))
        using(var a=ak.Handle){
            var area=Area(Prop(a,"PCP_TPM12_IDBINDING"),0);
            const string property="PCP_TPM12_IDACTIVATION";
            var secret=new byte[512];
            try{
                int n;
                Check(NCryptSetProperty(a,property,blob,blob.Length,0));
                Check(NCryptGetProperty(a,property,secret,secret.Length,out n,0));
                if(n!=32)throw new CryptographicException();
                var input=Encoding.ASCII.GetBytes("TID-EK1|").Concat(secret.Take(n))
                    .Concat(Encoding.ASCII.GetBytes(id+mount)).Concat(area).ToArray();
                try{using(var hash=SHA256.Create())return hash.ComputeHash(input);}
                finally{Array.Clear(input,0,input.Length);}
            }finally{Array.Clear(secret,0,secret.Length);}
        }
    }
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe,out int pid);
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe,out int pid);
    static bool Admin(){
        using(var user=WindowsIdentity.GetCurrent())
            return new WindowsPrincipal(user).IsInRole(WindowsBuiltInRole.Administrator);
    }
    static int Helper(string token){
        try{
            if(!Regex.IsMatch(token,@"\A[a-f0-9]{32}\z")||!Admin())return 2;
            using(var pipe=new NamedPipeClientStream(".","TidDrive-EK-"+token,PipeDirection.InOut,
                    PipeOptions.Asynchronous,TokenImpersonationLevel.Anonymous)){
                pipe.Connect(5000);
                int pid;
                if(!GetNamedPipeServerProcessId(pipe.SafePipeHandle,out pid))return 3;
                using(var caller=Process.GetProcessById(pid))
                    if(!String.Equals(caller.MainModule.FileName,Assembly.GetExecutingAssembly().Location,
                                      StringComparison.OrdinalIgnoreCase))return 4;
                var packet=ReadPacket(pipe,392);
                if(!packet.Wait(5000))return 5;
                byte[] request=packet.Result;
                var digest=LocalActivation(Encoding.ASCII.GetString(request,0,32),
                    Encoding.ASCII.GetString(request,32,32),request.Skip(64).ToArray());
                pipe.Write(digest,0,digest.Length);
                return 0;
            }
        }catch{return 1;}
    }
    static async Task<byte[]> ReadPacket(Stream pipe,int count){
        var input=new byte[count];
        for(int pos=0;pos<count;){
            int n=await pipe.ReadAsync(input,pos,count-pos).ConfigureAwait(false);
            if(n==0)throw new EndOfStreamException();
            pos+=n;
        }
        return input;
    }
    static async Task<byte[]> Activate(string id,string mount,byte[] blob){
        if(Admin())return LocalActivation(id,mount,blob);
        string token=RandomId();
        var security=new PipeSecurity();
        security.SetAccessRuleProtection(true,false);
        using(var user=WindowsIdentity.GetCurrent())
            security.AddAccessRule(new PipeAccessRule(user.User,PipeAccessRights.FullControl,AccessControlType.Allow));
        using(var pipe=new NamedPipeServerStream("TidDrive-EK-"+token,PipeDirection.InOut,1,
                  PipeTransmissionMode.Byte,PipeOptions.Asynchronous,512,512,security)){
            var start=new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,"--activate-pluton "+token){
                UseShellExecute=true,Verb="runas",WorkingDirectory=Environment.SystemDirectory,WindowStyle=ProcessWindowStyle.Hidden};
            using(var child=Process.Start(start)){
                var ready=pipe.WaitForConnectionAsync();
                if(await Task.WhenAny(ready,Task.Delay(10000)).ConfigureAwait(false)!=ready)throw new TimeoutException();
                await ready.ConfigureAwait(false);
                int pid;
                if(!GetNamedPipeClientProcessId(pipe.SafePipeHandle,out pid)||pid!=child.Id)throw new CryptographicException();
                byte[] packet=Encoding.ASCII.GetBytes(id+mount).Concat(blob).ToArray();
                pipe.Write(packet,0,packet.Length);
                var digest=ReadPacket(pipe,32);
                if(await Task.WhenAny(digest,Task.Delay(30000)).ConfigureAwait(false)!=digest)throw new TimeoutException();
                return await digest.ConfigureAwait(false);
            }
        }
    }
    static async Task<Reply> Factory(Profile p,string mount,Action checkedChain=null){
        p=new Profile{id=p.id,endpoint=p.endpoint,region=p.region,mode="confirm"};
        byte[] nonce;
        using(var ak=Authority(p.id,false))
        using(var provider=ak.ProviderHandle)
        using(var a=ak.Handle){
            var area=Area(Prop(a,"PCP_TPM12_IDBINDING"),0);
            var certs=EkCertificates(provider,"PCP_RSA_EKNVCERT",1)
                .Concat(EkCertificates(provider,"PCP_INTERMEDIATE_CA_EKCERT",2)).ToArray();
            var fields=new Dictionary<string,string>{{"ak",Convert.ToBase64String(area)}};
            var reply=await Request(p,"ek_begin",mount,evidence:fields,certs:certs).ConfigureAwait(false);
            if(!reply.ek_chain)throw new CryptographicException();
            if(checkedChain!=null)checkedChain();
            if(checkedChain!=null)Console.WriteLine(reply.ek_alias?"Pluton certificate signatures verified (SVN04/SVN06 alias).":
                                              "Pluton certificate signatures verified.");
            var blob=Convert.FromBase64String(reply.credential);
            if(blob.Length!=328)throw new CryptographicException();
            nonce=await Activate(p.id,mount,blob).ConfigureAwait(false);
        }
        var claim=await Claim(p,nonce,false).ConfigureAwait(false);
        var verified=await Request(p,"ek_finish",mount,evidence:claim.Item1).ConfigureAwait(false);
        if(!verified.ek_verified)throw new CryptographicException();
        return verified;
    }

    // Called by the AWS SDK in rclone. Never pass an access key on a command line.
    static int Lease() {
        string mount=Environment.GetEnvironmentVariable("TID_MOUNT");
        if (!Regex.IsMatch(mount??"","^[a-f0-9]{32}$")) return 1;
        Profile p=LoadProfile();
        var grant=Request(p,"lease",mount).GetAwaiter().GetResult();
        if (grant.wait || String.IsNullOrEmpty(grant.access) || String.IsNullOrEmpty(grant.secret)) return 1;
        var expires=DateTimeOffset.FromUnixTimeSeconds(grant.expires-30).UtcDateTime;
        var json=Json.Serialize(new {Version=1,AccessKeyId=grant.access,SecretAccessKey=grant.secret,Expiration=expires.ToString("yyyy-MM-ddTHH:mm:ssZ")});
        using (var stream=Console.OpenStandardOutput()) {
            var bytes=Encoding.UTF8.GetBytes(json);
            stream.Write(bytes,0,bytes.Length);
        }
        return 0;
    }
    static string Letter() {
        string letter=DrivePresentation.FreeLetter(Environment.GetLogicalDrives());
        if(letter==null)throw new InvalidOperationException("Нет свободной буквы для диска.");
        return letter;
    }
    static Process StartDrive(Profile p,string mount,string drive) {
        string ini=Path.Combine(Root,"provider.ini");
        // The Windows AWS SDK process launcher misparses a quoted path with spaces.
        // Set the protected installation directory explicitly and avoid PATH lookup.
        File.WriteAllText(ini,"[tid]\ncredential_process = .\\TIDDrive.exe --lease\n", new UTF8Encoding(false));
        string args="mount \":s3:kvm/Portable KVM\" "+drive+@" --config NUL --network-mode --volname \\"+Regex.Replace(new Uri(p.endpoint).IdnHost,@"[^a-zA-Z0-9._-]","-")+@"\KVM "+
            "--s3-provider Other --s3-profile tid --s3-env-auth --s3-endpoint "+p.endpoint+" --s3-region "+p.region+
            " --s3-force-path-style --s3-directory-markers --s3-no-check-bucket --s3-sign-accept-encoding=false"+
            // Guard lists the provider's modification time in LastModified.
            // Avoid a separate WAN HEAD per file without skipping upload checks.
            " --header-upload \"X-Amz-Meta-Nanokvm-Write-Policy: versioned-v1\" --use-server-modtime --vfs-cache-mode off --dir-cache-time 5s --no-console";
        var start=new ProcessStartInfo(Path.Combine(Root,"rclone.exe"),args) { WorkingDirectory=Root,UseShellExecute=false,CreateNoWindow=true };
        var env=start.EnvironmentVariables;
        foreach (string key in env.Keys.Cast<string>().ToArray())
            if (key.StartsWith("RCLONE_",StringComparison.OrdinalIgnoreCase)||key.StartsWith("AWS_",StringComparison.OrdinalIgnoreCase)) env.Remove(key);
        env["AWS_CONFIG_FILE"]=ini;
        env["AWS_SHARED_CREDENTIALS_FILE"]=ini;
        env["AWS_EC2_METADATA_DISABLED"]="true";
        env["TID_MOUNT"]=mount;
        return Process.Start(start);
    }
    static readonly string Target=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"TID Guard","Remote","TIDDrive.exe");
    static readonly bool Installer=!String.Equals(Application.ExecutablePath,Target,StringComparison.OrdinalIgnoreCase);
    readonly Label state=new DriveLabel {Left=24,Top=286,Width=414,Height=78,TextAlign=ContentAlignment.TopCenter,ForeColor=Color.FromArgb(188,196,208)};
    readonly Label title=new DriveLabel {Left=12,Top=239,Width=438,Height=46,TextAlign=ContentAlignment.MiddleCenter,Font=new Font("Segoe UI Semibold",18)};
    readonly TextBox invite=new TextBox {Left=42,Top=376,Width=218,MaxLength=4096,UseSystemPasswordChar=true,BorderStyle=BorderStyle.None,ForeColor=Color.White,BackColor=Color.FromArgb(30,33,39)};
    readonly Button connect=new ActionKey(30,424,402,true);
    readonly Button remove=new ActionKey(30,364,235,false){Text="Забыть устройство"};
    readonly Button paste=new ActionKey(288,362,144,false){Text="Вставить код"};
    readonly Panel field=new CodeField {Left=30,Top=362,Width=247,Height=48,BackColor=Ink};
    CancellationTokenSource active;
    Process worker;
    readonly DriveWake wake=new DriveWake();
    readonly System.Windows.Forms.Timer wakeTimer=new System.Windows.Forms.Timer{Interval=2000};
    string stopReason;
    bool quitting;
    bool installing,installApproved;
    readonly DeviceArt art=new DeviceArt();
    readonly Button closeButton=new CloseKey();
    readonly LinkLabel terms=new LinkLabel{Top=363,Left=30,Width=402,Height=35,Text="Условия использования WinFsp",LinkColor=Color.LightSteelBlue,TextAlign=ContentAlignment.MiddleCenter,Visible=false};
    TaskCompletionSource<bool> driverConsent;
    static readonly Color Ink=Color.Black;
    readonly Button settings=new ActionKey(277,364,155,false){Text="Настройки",Visible=false};
    readonly Button details=new ActionKey(382,380,50,false){Text="ⓘ",AccessibleName="Об обновлении",Visible=false};
    NotifyIcon tray;
    string mapped;
    string lastDriveState="Нет подключения";
    string kvmHost="";
    DateTimeOffset? lastMounted;
    void RecordState(DriveEvent entry){
        try {
            var letters=Environment.GetLogicalDrives();
            bool running=worker!=null&&!worker.HasExited;
            bool visible=mapped!=null&&letters.Contains(mapped+"\\",StringComparer.OrdinalIgnoreCase);
            Record(entry,DrivePresentation.Snapshot(mapped,DrivePresentation.FreeLetter(letters),running,
                visible,tray!=null&&tray.Visible,File.Exists(FileName),wake.Pending,lastMounted));
        }catch(IOException){Record(entry);}catch(InvalidOperationException){Record(entry);}
        catch(UnauthorizedAccessException){Record(entry);}catch(System.ComponentModel.Win32Exception){Record(entry);}
    }
    ToolStripItem driveSummary,driveOpen,driveStart,driveStop,driveCheck,driveAccess,driveFactory;
    static bool HasDriver(){
        return File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),"WinFsp","bin","winfsp-x64.dll"))
            || File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"WinFsp","bin","winfsp-x64.dll"));
    }
    bool modal;
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr hwnd,int attr,ref int value,int size);
    protected override void OnHandleCreated(EventArgs e){
        base.OnHandleCreated(e);
        int round=2;
        try{if(DwmSetWindowAttribute(Handle,33,ref round,4)==0)return;}catch{}
        SizeChanged+=delegate{RoundWindow();};RoundWindow();
    }
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr window);
    float layoutScale=1;
    void ResizeForDpi(int dpi){
        float next=Math.Max(1f,dpi/96f);
        if(Math.Abs(next-layoutScale)<.001f)return;
        float ratio=next/layoutScale;
        layoutScale=next;
        SuspendLayout();
        try{
            int h=(int)Math.Round(ClientSize.Height*ratio);
            foreach(Control item in Controls)item.Scale(new SizeF(ratio,ratio));
            ClientSize=new Size((int)Math.Round(462*next),h);
        }finally{ResumeLayout(true);}
        Invalidate(true);
    }
    protected override void OnLoad(EventArgs e){
        base.OnLoad(e);
        ResizeForDpi((int)GetDpiForWindow(Handle));
        CenterToScreen();
    }
    protected override void WndProc(ref Message m){
        if(m.Msg==0x02E0 && IsHandleCreated){
            var bounds=(RectangleNative)Marshal.PtrToStructure(m.LParam,typeof(RectangleNative));
            ResizeForDpi((int)m.WParam&65535);
            Location=new Point(bounds.x,bounds.y);
            return;
        }
        base.WndProc(ref m);
    }
    [StructLayout(LayoutKind.Sequential)]struct RectangleNative{public int x,y,right,bottom;}
    void RoundWindow(){
        int w=ClientSize.Width,h=ClientSize.Height,d=Math.Max(16,w/21);
        if(w<d||h<d)return;
        using(var path=new GraphicsPath()){
            path.AddArc(0,0,d,d,180,90);path.AddArc(w-d,0,d,d,270,90);
            path.AddArc(w-d,h-d,d,d,0,90);path.AddArc(0,h-d,d,d,90,90);path.CloseFigure();
            Region=new Region(path);
        }
    }
    void Reveal(){Show();WindowState=FormWindowState.Normal;Activate();}
    const string OptionsKey=@"Software\TID Guard\Drive";
    const string RunKey=@"Software\Microsoft\Windows\CurrentVersion\Run";
    static bool Option(int index) {
        using(var k=Registry.CurrentUser.OpenSubKey(index==2?RunKey:OptionsKey)){
            if(k==null)return false;
            return DrivePresentation.Enabled(index,k.GetValue(index==2?"Tid Drive":"RequestOnLaunch"),Target);
        }
    }
    readonly ActionKey[] shortcuts=new ActionKey[4];
    int selected;
    string probe="";
    bool checking;
    bool HasDrive(){
        return mapped!=null && worker!=null && !worker.HasExited &&
            Environment.GetLogicalDrives().Any(x=>String.Equals(x,mapped+"\\",StringComparison.OrdinalIgnoreCase));
    }
    bool Dashboard {get{return installApproved && File.Exists(FileName) && !expiredScreen && (active==null || mapped!=null);}}
    void DashboardLayout(bool show){
        if(shortcuts[0]==null)return;
        foreach(var b in shortcuts)b.Visible=show;
        float z=ClientSize.Width/462f;
        title.SetBounds((int)(12*z),(int)((show?226:239)*z),(int)(438*z),(int)(46*z));
        state.SetBounds((int)(22*z),(int)((show?271:291)*z),(int)(418*z),(int)((show?34:78)*z));
        if(show){
            remove.Visible=mapped==null;
            remove.SetBounds((int)(30*z),(int)(424*z),(int)(194*z),(int)(48*z));
            settings.Visible=false;
            connect.SetBounds((int)((mapped==null?236:30)*z),(int)(424*z),(int)((mapped==null?196:402)*z),(int)(48*z));
        }else{
            connect.Left=(int)(30*z);connect.Width=(int)(402*z);
            remove.Visible=false;
        }
        SyncArt();
    }
    void SyncArt(){
        if(IsDisposed||shortcuts[0]==null)return;
        bool auto=Option(2), ask=Option(3);
        shortcuts[2].EnabledOption=auto;
        shortcuts[3].EnabledOption=ask;
        shortcuts[2].AccessibleDescription=auto?"Включено":"Выключено";
        shortcuts[3].AccessibleDescription=ask?"Включено":"Выключено";
        for(int i=0;i<4;i++){shortcuts[i].Selected=i==selected;shortcuts[i].Invalidate();}
        art.Sync(Dashboard,selected,auto,ask,probe);
        if(tray!=null){
            bool mounted=HasDrive();
            string info=DrivePresentation.TrayState(mapped,mounted,active!=null,wake.Pending,checking,
                File.Exists(FileName),lastDriveState);
            driveSummary.Text=DrivePresentation.Summary(info,kvmHost,98);
            tray.Text=DrivePresentation.Summary(info,kvmHost,63);
            driveAccess.Enabled=driveCheck.Enabled=driveFactory.Enabled=Dashboard&&!modal&&!checking;
            driveStart.Enabled=active==null&&!modal&&!checking&&Dashboard;
            driveStop.Enabled=(active!=null||wake.Pending)&&!modal;
            driveOpen.Enabled=mounted;
        }
    }
    void Choose(int n){
        if(!Dashboard||modal||n<0||n>3)return;
        selected=n;SyncArt();
    }
    async Task RunAction(int n){
        if(!Dashboard||modal||n<0||n>3)return;
        Choose(n);
        if(n==1){if(!checking)await Preferences();return;}
        if(n>=2){
            try{
                bool enable=!Option(n);
                using(var key=Registry.CurrentUser.CreateSubKey(n==2?RunKey:OptionsKey)){
                    if(n==2){
                        if(enable)key.SetValue("Tid Drive","\""+Target+"\" --tray");
                        else key.DeleteValue("Tid Drive",false);
                    }else key.SetValue("RequestOnLaunch",enable?1:0,RegistryValueKind.DWord);
                }
                if(n==3&&!enable){
                    wake.Cancel();wakeTimer.Stop();
                    if(active==null)lastDriveState="Диск отключён.";
                }
                state.Text=n==2?(enable?"Запускать вместе с Windows":"Запускать вручную"):
                    (enable?"При запуске запрашивать доступ у KVM":"Подключение только по кнопке");
            }catch{state.Text="Не удалось сохранить настройку Windows.";}
            SyncArt();return;
        }
        if(checking)return;
        checking=true;connect.Enabled=active!=null;
        probe="checking";state.Text="Проверяем связь с KVM…";SyncArt();
        string line;
        try{
            var p=LoadProfile();
            kvmHost=new Uri(p.endpoint).IdnHost;
            var watch=Stopwatch.StartNew();
            string attempt=RandomId();
            var answer=await Request(p,"status",attempt);
            if(!answer.tpm_required)throw new CryptographicException();
            await Attest(p,attempt,false);
            if(String.IsNullOrEmpty(answer.mode))throw new InvalidOperationException();
            bool mounted=HasDrive();
            line=DrivePresentation.Diagnostic(answer.pending||answer.wait,answer.mode=="confirm",answer.ek_verified,
                HasDriver(),File.Exists(Path.Combine(Root,"rclone.exe")),mounted?mapped:null,mapped!=null,
                mounted?null:DrivePresentation.FreeLetter(Environment.GetLogicalDrives()),watch.ElapsedMilliseconds,out probe);
        }catch(CryptographicException){probe="failed";line="Проверьте ключ устройства в Windows.";}
        catch(InvalidOperationException e){probe="failed";line=e.Message=="Нет свободной буквы для диска."?e.Message:"Guard отклонил запрос. Проверьте привязку.";}
        catch(FileNotFoundException){probe="failed";line="Нет привязки. Вставьте код из Storage.";}
        catch{probe="failed";line="Нет ответа. Проверьте сеть.";}
        RecordState(probe=="ok"?DriveEvent.GuardOnlineDiskOn:probe=="offlineDisk"?DriveEvent.GuardOnlineDiskOff:
            probe=="pending"?DriveEvent.WaitingForApproval:DriveEvent.CheckFailed);
        checking=false;
        if(IsDisposed)return;
        connect.Enabled=true;
        if(active==null&&!wake.Pending)lastDriveState=probe=="offlineDisk"?"Диск отключён":line;
        if(Dashboard&&selected==0)state.Text=line;
        SyncArt();
    }
    void BindDashboard(){
        var labels=new[]{"Проверить связь","Права доступа","Запуск с Windows","Запрос при запуске"};
        for(int i=0;i<4;i++){
            int n=i;
            var b=shortcuts[i]=new ActionKey(30+(i%2)*206,308+(i/2)*54,196,false){Text=labels[i],Glyph=i,Visible=false,AccessibleName=labels[i]};
            b.Font=new Font("Segoe UI Semibold",9.5f);
            if(n>=2)b.AccessibleName=n==2?"Запускать с Windows":"Запрашивать доступ при запуске";
            b.Click+=async delegate{await RunAction(n);};
            b.Enter+=delegate{Choose(n);};
            Controls.Add(b);
            if(Visible)b.Scale(new SizeF(ClientSize.Width/462f,ClientSize.Width/462f));
        }
        art.Action=async delegate(string msg){
            if(!Visible||!Dashboard||modal)return;
            for(int i=0;i<4;i++){
                if(msg=="select"+i){Choose(i);return;}
                if(msg=="run"+i){await RunAction(i);return;}
            }
        };
    }
    async Task CheckFactory(){
        if(modal||checking||!Dashboard||!File.Exists(FileName))return;
        bool chain=false;
        try{
            var p=LoadProfile();
            if(!await Ask("Проверить TPM Pluton?","Публичные сертификаты чипа получит только\nваша KVM ("+
                    new Uri(p.endpoint).IdnHost+").","Проверить"))return;
            checking=true;
            probe="checking";SyncArt();
            state.Text="Проверяем сертификаты Pluton…";
            await Factory(p,RandomId(),()=>chain=true);
            probe="ok";
            state.Text="Происхождение ключа TPM подтверждено";
        }catch(Exception){
            probe="failed";
            state.Text=chain?"Сертификаты верны. Ответ TPM не подтверждён.":
                "Не удалось проверить сертификаты Pluton.";

        }finally{checking=false;SyncArt();}
    }
    void SetupTray(){
        var menu=new ContextMenuStrip{BackColor=Ink,ForeColor=Color.White,ShowImageMargin=false,RenderMode=ToolStripRenderMode.System};
        driveSummary=menu.Items.Add("Tid Drive",null,delegate{Reveal();});
        menu.Items.Add(new ToolStripSeparator());
        driveOpen=menu.Items.Add("Открыть диск",null,delegate{if(HasDrive())Process.Start("explorer.exe",mapped+"\\");else Reveal();});
        menu.Items.Add("Настройки",null,delegate{Reveal();});
        driveCheck=menu.Items.Add("Проверить связь",null,async delegate{Reveal();await RunAction(0);});
        menu.Items.Add("Журнал подключений",null,delegate{
            try{Process.Start(Path.Combine(Environment.SystemDirectory,"notepad.exe"),"\""+LogPath+"\"");}
            catch(Exception){Reveal();state.Text="Не удалось открыть журнал.";}
        });
        driveFactory=menu.Items.Add("Проверить TPM Pluton",null,async delegate{Reveal();await CheckFactory();});
        driveAccess=menu.Items.Add("Права доступа",null,async delegate{Reveal();await RunAction(1);});
        driveStart=menu.Items.Add("Подключить",null,async delegate{Reveal();if(Dashboard&&active==null&&!modal)await Toggle();});
        driveStop=menu.Items.Add("Отключить",null,delegate{if(!modal){ManualStop();Reveal();}});
        menu.Items.Add("Выйти",null,delegate{Reveal();Close();});
        tray=new NotifyIcon{Icon=Icon,Text="Tid Drive",ContextMenuStrip=menu,Visible=true};
        tray.DoubleClick+=delegate{Reveal();};
        menu.Opening+=delegate{SyncArt();};
        FormClosed+=delegate{tray.Dispose();menu.Dispose();};
    }
    Panel Sheet(){
        var sheet=new Panel{BackColor=Ink,Dock=DockStyle.Fill};
        Controls.Add(sheet);sheet.BringToFront();sheet.MouseDown+=Drag;
        return sheet;
    }
    static void LabelAt(Panel parent,string value,int y,int h,float size,bool bold){
        parent.Controls.Add(new DriveLabel{Left=20,Width=422,Top=y,Height=h,Text=value,TextAlign=ContentAlignment.MiddleCenter,
            Font=new Font(bold?"Segoe UI Semibold":"Segoe UI",size),ForeColor=bold?Color.White:Color.Silver});
    }
    void Fit(Panel sheet){
        float factor=ClientSize.Width/462f;
        foreach(Control item in sheet.Controls)item.Scale(new SizeF(factor,factor));
    }
    async Task<bool> Ask(string caption,string description,string yes){
        var response=new TaskCompletionSource<bool>();
        using(var sheet=Sheet()){
            modal=true;
            LabelAt(sheet,caption,146,52,17,true);LabelAt(sheet,description,207,80,11,false);
            var ok=new ActionKey(237,326,195,true){Text=yes};
            var cancel=new ActionKey(30,326,195,false){Text="Отмена"};
            sheet.Controls.AddRange(new Control[]{ok,cancel});Fit(sheet);
            cancel.Click+=delegate{response.TrySetResult(false);};
            ok.Click+=delegate{response.TrySetResult(true);};
            cancel.Focus();
            try{return await response.Task;}finally{modal=false;}
        }
    }
    async Task Preferences(){
        if(modal||!File.Exists(FileName))return;
        modal=true;
        string attempt=RandomId();Profile profile=null;bool waiting=false;
        string notice=null;
        using(var sheet=Sheet()){
            try{
                LabelAt(sheet,"Настройки доступа",16,50,17,true);
                LabelAt(sheet,"Загружаем права…",190,60,11,false);
                var exit=new ActionKey(30,424,130,false){Text="Назад"};
                var submit=new ActionKey(172,424,260,true){Text="Отправить на KVM"};
                var result=new TaskCompletionSource<bool>();
                profile=LoadProfile();
                var current=await Request(profile,"preferences",attempt);
                sheet.Controls[1].Dispose();
                LabelAt(sheet,current.remembered?"KVM запомнила этот ПК":"Каждое подключение подтверждается на KVM",74,45,11,false);
                string[] keys={"download","upload","mkdir","delete"};
                string[] names={"Скачивание файлов","Загрузка файлов","Создание папок","Удаление файлов"};
                var checks=new CheckBox[4];
                for(int i=0;i<4;i++){
                    checks[i]=new CheckBox{Left=42,Top=135+50*i,Width=374,Height=44,Text=names[i],
                        Checked=current.rights.Contains(keys[i]),CheckAlign=ContentAlignment.MiddleRight,Cursor=Cursors.Hand};
                    sheet.Controls.Add(checks[i]);
                }
                LabelAt(sheet,"После свайпа на KVM диск отключится.\nЗавершите копирование перед изменением прав.",352,60,10,false);
                sheet.Controls.AddRange(new Control[]{exit,submit});Fit(sheet);
                exit.Click+=delegate{result.TrySetResult(false);};
                submit.Click+=delegate{result.TrySetResult(true);};
                if(!await result.Task)return;
                string mode="confirm";
                string[] rights=keys.Where((x,i)=>checks[i].Checked).ToArray();
                if(checks[1].Checked&&checks[3].Checked)rights=rights.Concat(new[]{"overwrite"}).ToArray();
                if(mode==current.mode&&rights.OrderBy(x=>x).SequenceEqual(current.rights.OrderBy(x=>x)))return;
                submit.Enabled=exit.Enabled=false;
                if(!(await Request(profile,"status",attempt)).ek_verified)await Factory(profile,attempt);
                await Attest(profile,attempt,false);
                var reply=await Request(profile,"settings",attempt,null,mode,rights,current.revision);
                waiting=true;
                if(!Regex.IsMatch(reply.code??"","^[0-9]{6}$"))throw new InvalidDataException();
                foreach(Control item in sheet.Controls)item.Visible=false;
                var dial=new DeviceArt();sheet.Controls.Add(dial);
                dial.Match(reply.code.Substring(0,3)+" "+reply.code.Substring(3));
                dial.Countdown(reply.approval_until-reply.server_time);
                LabelAt(sheet,"Подтвердите на KVM",246,50,17,true);
                LabelAt(sheet,"Сверьте код и проверьте новые права.",304,54,11,false);
                var cancel=new ActionKey(30,410,402,false){Text="Отменить запрос"};
                bool cancelled=false;cancel.Click+=delegate{cancelled=true;cancel.Enabled=false;};
                sheet.Controls.Add(cancel);
                foreach(Control item in sheet.Controls)if(item.Visible)item.Scale(new SizeF(ClientSize.Width/462f,ClientSize.Width/462f));
                do{
                    await Task.Delay(900);
                    reply=await Request(profile,cancelled?"withdraw":"decision",attempt);
                }while(reply.wait&&!dial.Expired);
                waiting=reply.wait;
                if(reply.outcome=="approve"){
                    Stop();profile.mode=reply.mode;Save(profile);notice="Настройки сохранены. Подключите диск снова.";
                }else if(reply.expired||reply.wait)notice="Время истекло. Повторите запрос в настройках.";
                else notice="Изменения отменены.";
            }catch{notice="Проверьте соединение и настройки на KVM.";}
            finally{
                if(waiting)Withdraw(profile,attempt);
                modal=false;
                if(notice!=null)state.Text=notice;
            }
        }
    }
    static async void Withdraw(Profile p,string id){try{await Request(p,"withdraw",id);}catch{}}
    void Drag(object sender,MouseEventArgs ev){
        if(ev.Button!=MouseButtons.Left)return;
        var start=Cursor.Position;var origin=Location;
        Control area=(Control)sender;
        MouseEventHandler move=null;
        move=delegate(object _,MouseEventArgs mouse){
            if(mouse.Button==MouseButtons.Left){
                Point p=Cursor.Position;
                Location=new Point(origin.X+p.X-start.X,origin.Y+p.Y-start.Y);
            }
        };
        EventHandler end=null;
        end=delegate { area.MouseMove-=move;area.MouseCaptureChanged-=end; };
        area.MouseMove+=move;area.MouseCaptureChanged+=end;
    }
    protected override void OnPaint(PaintEventArgs e) {
        base.OnPaint(e);
        float scale=ClientSize.Width/462f;
        using(var brand=new Font("Segoe UI Semibold",13*scale,FontStyle.Regular,GraphicsUnit.Pixel))
        using(var brush=new SolidBrush(Color.FromArgb(218,218,222))){
            e.Graphics.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            e.Graphics.DrawString("Tid Drive",brand,brush,29*scale,18*scale);
        }
        using(var line=new Pen(Color.FromArgb(54,58,66)))e.Graphics.DrawRectangle(line,0,0,ClientSize.Width-1,ClientSize.Height-1);
    }
    void Step(int percent,string stage){
        title.Text=stage;
        art.Progress(percent);
    }
    public TIDDrive() : this(Installer) {}
    internal TIDDrive(bool setup) {
        Text="Tid Drive";
        Font=new Font("Segoe UI",10.5f);
        BackColor=Color.Black;
        ForeColor=Color.White;
        // Geometry is authored in 96-dpi pixels. WinForms autoscaling also ran
        // during construction, shrinking the controls before the HWND existed.
        AutoScaleMode=AutoScaleMode.None;
        ClientSize=new Size(462,502);
        StartPosition=FormStartPosition.CenterScreen;
        FormBorderStyle=FormBorderStyle.None;
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        DoubleBuffered=true;
        MouseDown+=Drag;art.MouseDown+=Drag;title.MouseDown+=Drag;
        closeButton.Click+=delegate {if(installApproved&&File.Exists(FileName)&&!modal){if(expiredScreen)ResetUI();Hide();}else if(!modal)Close();};
        terms.LinkClicked+=delegate {Process.Start("https://github.com/winfsp/winfsp/blob/v2.2/License.txt");};
        MaximizeBox=false;
        Controls.AddRange(new Control[]{closeButton,art,title,state,connect,terms,details,settings});
        closeButton.BringToFront();
        connect.Click+=async delegate {
            if(driverConsent!=null){var accepted=driverConsent;accepted.TrySetResult(true);return;}
            if(newCode){ResetUI();paste.PerformClick();return;}
            if(setup&&!installApproved)await Install();else await Toggle();
        };
        FormClosing+=delegate(object sender,FormClosingEventArgs e){
            if(modal && e.CloseReason==CloseReason.UserClosing){e.Cancel=true;return;}
            if(installing && e.CloseReason==CloseReason.UserClosing){
                e.Cancel=true;
                if(driverConsent!=null)driverConsent.TrySetResult(false);
                else state.Text="Дождитесь завершения установки.";
            }
        };
        Shown+=delegate{art.LiveModel();};
        if(setup){
            bool installed=File.Exists(Target);
            title.Text=installed?"Обновление Tid Drive":"Tid Drive";
            state.Text="Версия "+Application.ProductVersion;
            details.Visible=true;connect.Width=340;
            details.Click+=delegate{Process.Start("https://github.com/timenti/TID-Guard/releases/tag/v0.8.4");};
            connect.Text=installed?"Обновить":"Установить";
            connect.Top=380;
            ClientSize=new Size(462,458);
            return;
        }
        BindDashboard();Ready();
    }
    void Ready(){
        if(shortcuts[0]==null)BindDashboard();
        installApproved=true;
        details.Visible=false;connect.Width=(int)Math.Round(ClientSize.Width*402.0/462);
        SetupTray();settings.Click+=async delegate{await Preferences();};
        art.Idle();
        Controls.AddRange(new Control[]{invite,field,paste,remove});
        invite.BringToFront();
        paste.Click+=delegate {
            try {
                string code=Clipboard.GetText().Trim();
                if (code.Length>4096 || !code.StartsWith("{") || !code.EndsWith("}")) {
                    state.Text="В Storage нажмите «Скопировать код».\nШесть цифр нужны только для сверки.";return;
                }
                invite.Text=code;
                state.Text="Код вставлен. Нажмите «Подключить»\nи проверьте адрес вашей KVM.";
            } catch { state.Text="Не удалось вставить код. Попробуйте снова."; }
        };

        remove.Click+=async delegate {
            if (!await Ask("Забыть устройство?","Привязка удалится с этого компьютера.\nОтозвать доступ можно на KVM.","Забыть")) return;
            try {
                var p=LoadProfile();
                if (CngKey.Exists("TID-"+p.id,Platform)) using (var key=CngKey.Open("TID-"+p.id,Platform)) key.Delete();
                DropAuthority(p.id);
                File.Delete(FileName);
                ResetUI();return;
            } catch {}
            {
                state.Text="Не удалось удалить локальную привязку.";
                if(File.Exists(FileName)&&await Ask("Сохранить копию?","Профиль повреждён. Сохранить его отдельно?","Сохранить")){
                    try{File.Move(FileName,FileName+"."+RandomId()+".bak");ResetUI();}catch{state.Text="Не удалось сохранить копию профиля.";}
                }
            }
        };
        Record(DriveEvent.Started);
        wakeTimer.Tick+=RetryAfterWake;
        SystemEvents.SessionSwitch+=OnSwitch;
        SystemEvents.PowerModeChanged+=OnPower;
        FormClosing+=delegate(object sender,FormClosingEventArgs e) {
            if(e.Cancel)return;
            quitting=true;wake.Cancel();wakeTimer.Dispose();Record(DriveEvent.Quit);
            Stop();SystemEvents.SessionSwitch-=OnSwitch;SystemEvents.PowerModeChanged-=OnPower;
        };
        ResetUI();
    }
    async void AutoConnect(){
        if(quitting||IsDisposed||active!=null)return;
        try {
            if(!File.Exists(FileName)){Record(DriveEvent.ProfileMissing);return;}
            if(!Option(3)){Record(DriveEvent.AutoDisabled);return;}
            await Toggle(true);
        }catch {
            Record(DriveEvent.RequestFailed);
            if(!IsDisposed)state.Text="Не удалось начать подключение. Проверьте настройки Tid Drive.";
        }
    }
    async Task Install() {
        if(installing)return;
        details.Visible=false;connect.Width=(int)Math.Round(ClientSize.Width*402.0/462);
        installing=true;connect.Enabled=false;connect.Text="Установка…";
        string temp=Path.Combine(Path.GetTempPath(),"TID-"+RandomId());
        bool restoreRequired=false;
        try {
            Directory.CreateDirectory(Path.Combine(temp,"Storage"));
            foreach(string name in new[]{"Remote-Drive.ps1","PortableKVM.Common.ps1","Install-PortableKVM.ps1"}) {
                string path=Path.Combine(temp,name=="Remote-Drive.ps1"?"":"Storage",name);
                using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
                using(var reader=new StreamReader(stream,Encoding.UTF8,true))
                    File.WriteAllText(path,reader.ReadToEnd(),new UTF8Encoding(true));
            }
#if TID_DRIVE_BUNDLE
            foreach(string name in new[]{"tid-mount.exe","winfsp-2.2.26323.msi","rclone-NOTICE.txt"}){
                using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
                using(var file=new FileStream(Path.Combine(temp,name),FileMode.CreateNew,FileAccess.Write,FileShare.None)){
                    if(stream==null)throw new FileNotFoundException();
                    stream.CopyTo(file);
                }
            }
#endif
            var start=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -ExecutionPolicy RemoteSigned -File \""+Path.Combine(temp,"Remote-Drive.ps1")+"\" -Install -Prebuilt \""+Application.ExecutablePath+"\"")
                {WorkingDirectory=temp,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true};
            Step(2,"Подготовка");state.Text="Проверяем компоненты Tid Drive.";
            using(var child=Process.Start(start)) {
                string line;
                while((line=await child.StandardOutput.ReadLineAsync())!=null) {
                    if(line=="COMPONENTS"){Step(68,"Проверка компонентов");state.Text="Проверяем компонент диска и драйвер.";}
                    if(line=="RESTORE_REQUIRED")restoreRequired=true;
                    if(line=="RCLONE"){Step(4,"Загрузка rclone");state.Text="Подготавливаем сетевой диск.";}
                    if(line=="UNPACK"){Step(69,"Распаковка");state.Text="Контрольная сумма rclone проверена.";}
                    if(line=="WINFSP"){Step(75,"Загрузка WinFsp");state.Text="Подготавливаем драйвер для Проводника.";}
                    if(line.StartsWith("BYTES ")){
                        string[] parts=line.Split(' ');int value;
                        if(parts.Length==3&&Int32.TryParse(parts[2],out value)){
                            if(parts[1]=="rclone")Step(4+value*63/100,"Загрузка rclone");
                            if(parts[1]=="winfsp")Step(75+value*10/100,"Загрузка WinFsp");
                        }
                    }
                    if(line=="DRIVER"){
                        Step(86,"Драйвер WinFsp");
                        state.Text="Для сетевого диска нужен WinFsp 2.2.\nПосле нажатия подтвердите установку в Windows.";
                        driverConsent=new TaskCompletionSource<bool>();
                        terms.Top=connect.Top-terms.Height-4;terms.Visible=true;
                        connect.Text="Установить WinFsp";connect.Enabled=true;
                        bool yes=await driverConsent.Task;
                        driverConsent=null;connect.Enabled=false;terms.Visible=false;
                        child.StandardInput.WriteLine(yes?"install":"cancel");
                        child.StandardInput.Flush();
                        if(!yes){await Task.Run(()=>child.WaitForExit());installing=false;Close();return;}
                        connect.Text="Установка…";Step(90,"Установка WinFsp");
                        state.Text="Ожидаем завершения установки драйвера.";
                    }
                    if(line=="REBOOT"){state.Text="Завершите работу и перезагрузите Windows.\nЗатем снова запустите установщик.";title.Text="Нужна перезагрузка";connect.Visible=false;installing=false;return;}
                    if(line=="SHORTCUT"){Step(97,"Почти готово");state.Text="Добавляем Tid Drive в меню «Пуск».";}
                }
                await Task.Run(()=>child.WaitForExit());
                if(child.ExitCode!=0||!File.Exists(Target))throw new IOException();
            }
            Step(100,"Готово");state.Text="Tid Drive установлен.";
            await Task.Delay(750);
            installing=false;connect.Enabled=true;
            float factor=ClientSize.Width/462f;
            ClientSize=new Size(ClientSize.Width,(int)(502*factor));
            connect.Top=(int)(424*factor);
            Ready();
            if(Math.Abs(factor-1)>.01){
                foreach(Control item in new Control[]{invite,paste,field})item.Scale(new SizeF(factor,factor));
            }
        } catch {
            terms.Visible=false;driverConsent=null;art.Idle();title.Text="Установка прервана";
            state.Text=restoreRequired?"Не удалось завершить откат.\nСохранены резервные файлы .previous.\nНужно ручное восстановление.":
                "Проверьте компоненты и WinFsp.\nЗакройте предыдущую версию Tid Drive.\nЗапустите установщик без прав администратора.";
            connect.Text="Повторить";connect.Enabled=!restoreRequired;
        } finally {
            installing=false;
            try {Directory.Delete(temp,true);} catch(IOException){} catch(UnauthorizedAccessException){}
        }
    }
    bool expiredScreen;
    bool newCode;
    void ShowExpiry(bool fresh) {
        SuspendLayout();
        DashboardLayout(false);
        title.Text="Время истекло";art.Idle();art.Countdown(0);
        expiredScreen=true;
        newCode=fresh;
        ExpiryLayout(fresh?24:40);
        state.Visible=fresh;
        state.Height=(int)Math.Round(ClientSize.Height*0.095);
        field.Visible=invite.Visible=paste.Visible=remove.Visible=false;
        connect.Top=(int)Math.Round(ClientSize.Height*(fresh?0.75:0.72));
        if(fresh){
            invite.Clear();
            state.Text="Скопируйте новый код в Storage.";
            connect.Text="Вставить новый код";
        }else{
            state.Text="";
            connect.Text="Запросить снова";
        }
        ResumeLayout(true);
    }
    void ExpiryLayout(int offset){
        double unit=ClientSize.Height/502.0;
        art.Top=(int)Math.Round((45+offset)*unit);
        title.Top=(int)Math.Round((239+offset)*unit);
        state.Top=(int)Math.Round((286+offset)*unit);
    }
    void ResetUI() {
        expiredScreen=false;
        newCode=false;
        ExpiryLayout(0);
        state.Visible=true;
        state.Height=(int)Math.Round(ClientSize.Height*78.0/502);
        connect.Top=(int)Math.Round(ClientSize.Height*424.0/502);
        art.Idle();
        connect.Text="Подключить";
        bool known=File.Exists(FileName);
        if(!known)kvmHost="";
        title.Text=known?"Мой диск":"Подключить диск";
        settings.Visible=remove.Visible=remove.Enabled=known;
        field.Visible=paste.Visible=invite.Visible=!known;
        DashboardLayout(known);
        state.Text=known?"Диск отключён":"Storage → Подключения → Диск в Проводнике\nНажмите «Получить код», затем «Скопировать код».";
    }
    void OnPower(object source,PowerModeChangedEventArgs e) {
        if(e.Mode==PowerModes.Suspend)QueueTransition(DriveEvent.Sleep);
        if(e.Mode==PowerModes.Resume)QueueTransition(DriveEvent.Resume);
    }
    void OnSwitch(object source,SessionSwitchEventArgs e) {
        if(e.Reason==SessionSwitchReason.SessionLock)QueueTransition(DriveEvent.Locked);
        else if(e.Reason==SessionSwitchReason.SessionUnlock)QueueTransition(DriveEvent.Unlocked);
        else if(e.Reason==SessionSwitchReason.RemoteDisconnect || e.Reason==SessionSwitchReason.ConsoleDisconnect ||
            e.Reason==SessionSwitchReason.SessionLogoff)QueueTransition(DriveEvent.SessionEnded);
    }
    void QueueTransition(DriveEvent kind) {
        try {
            if(IsHandleCreated&&!IsDisposed)BeginInvoke((Action)delegate{
                if(quitting||IsDisposed)return;
                RecordState(kind);
                if(kind==DriveEvent.Resume||kind==DriveEvent.Unlocked){
                    wake.Wake(kind==DriveEvent.Unlocked);
                    if(wake.Awake&&wake.Pending&&!wakeTimer.Enabled){
                        Record(DriveEvent.WakeQueued);
                        wakeTimer.Interval=2000;
                        wakeTimer.Start();
                    }
                    return;
                }
                wakeTimer.Stop();
                if(kind==DriveEvent.SessionEnded)wake.Cancel();
                else wake.Pause(kind==DriveEvent.Sleep,(mapped!=null||restoring)&&active!=null&&!active.IsCancellationRequested,Option(3));
                if(active!=null){
                    stopReason=kind==DriveEvent.Sleep?"Диск отключён на время сна.":
                        kind==DriveEvent.Locked?"Диск отключён при блокировке Windows.":"Сеанс Windows завершён.";
                    Stop();
                }
            });
        }catch(InvalidOperationException){/* Window closed while Windows sent the event. */}
    }
    async void RetryAfterWake(object sender,EventArgs e) {
        if(quitting||IsDisposed)return;
        if(!wake.Take(Option(3)&&File.Exists(FileName),active!=null||checking||modal)){
            if(!wake.Pending||!wake.Awake){wakeTimer.Stop();Record(DriveEvent.WakeSkipped);}
            return;
        }
        wakeTimer.Stop();
        await Toggle(true);
    }
    void ManualStop(){
        wake.Cancel();wakeTimer.Stop();
        Record(DriveEvent.ManualStop);
        stopReason="Диск отключён.";
        if(active==null){lastDriveState=stopReason;state.Text=stopReason;SyncArt();}
        Stop();
    }
    // Wi-Fi can take a few seconds to come back. Only retry the status check.
    static async Task<Reply> InitialStatus(Profile p,string mount,bool afterWake,CancellationToken token){
        for(int i=0;;i++){
            token.ThrowIfCancellationRequested();
            try{return await Request(p,"status",mount);}
            catch(Exception error){
                if(!afterWake||i>=2||token.IsCancellationRequested||
                   !(error is HttpRequestException||error is TaskCanceledException))throw;
            }
            Record(DriveEvent.RetryStatus);
            await Task.Delay((i+1)*2000,token);
        }
    }
    void Stop() {
        if (active!=null) active.Cancel();
        if (worker!=null && !worker.HasExited) try {worker.Kill();} catch (InvalidOperationException) {}
    }
    async Task<Profile> Pair(string mount) {
        Invitation data;
        try {data=Json.Deserialize<Invitation>(invite.Text);}
        catch {throw new InvalidOperationException("Скопируйте полный код из Storage.");}
        finally {invite.Clear();}
        Uri uri;
        if (data==null || !Uri.TryCreate(data.endpoint,UriKind.Absolute,out uri) || uri.Scheme!="https" ||
            uri.UserInfo!="" || uri.PathAndQuery!="/" || uri.Fragment!="" ||
            !Regex.IsMatch(data.id??"","\\A[a-f0-9]{32}\\z") || !Regex.IsMatch(data.ticket??"","\\A[A-Za-z0-9_-]{43}\\z") ||
            !Regex.IsMatch(data.region??"","\\A[a-z0-9-]{1,48}\\z") || data.mode!="confirm")
            throw new InvalidOperationException("Проверьте строку подключения.");
        if (!await Ask("Это адрес вашей KVM?",uri.Authority,"Подключить"))
            throw new OperationCanceledException();
        var p=new Profile {id=data.id,endpoint=uri.GetLeftPart(UriPartial.Authority),region=data.region,mode=data.mode};
        var args=new CngKeyCreationParameters {Provider=Platform,ExportPolicy=CngExportPolicies.None,KeyUsage=CngKeyUsages.Signing};
        args.Parameters.Add(new CngProperty("Length",BitConverter.GetBytes(2048),CngPropertyOptions.None));
        using (var key=CngKey.Create(CngAlgorithm.Rsa,"TID-"+p.id,args)) {
            try {
                state.Text="Проверяем TPM. Подтвердите запрос Windows.";
                var reply=await PairProof(p,mount,data.ticket);
                if (!Regex.IsMatch(reply.code??"","^[0-9]{6}$")) throw new InvalidOperationException("Нет кода подтверждения.");
                title.Text="Подтвердите доступ";art.Match(reply.code.Substring(0,3)+" "+reply.code.Substring(3));
                state.Text="Сверьте цифры на экране KVM в «Устройствах».\nПодтвердите подключение свайпом.";
                art.Countdown(reply.approval_until-reply.server_time);
                invite.Visible=false;
            } catch {
                DiscardAttempt(p,mount);throw;
            }
        }
        return p;
    }
    static async void DiscardAttempt(Profile p,string mount) {
        try{await Request(p,"close",mount);}catch{}
        DropAuthority(p.id);
        try{using(var key=CngKey.Open("TID-"+p.id,Platform))key.Delete();}catch(CryptographicException){}
    }
    static async void CloseMount(Profile p,string mount) {
        try {await Request(p,"close",mount);} catch (Exception) { /* leases expire independently */ }
    }
    bool restoring;
    async Task Toggle(bool afterWake=false) {
        if (active!=null) {ManualStop();return;}
        if(checking || !wake.Awake || quitting)return;
        wake.Cancel();wakeTimer.Stop();
        if(!afterWake)wake.ResetDelay();
        if(afterWake&&!File.Exists(FileName))return;
        stopReason=null;probe="";
        if(art.Expired||expiredScreen){ResetUI();if(!File.Exists(FileName))return;}
        if(!File.Exists(FileName)&&String.IsNullOrWhiteSpace(invite.Text)){state.Text="Сначала вставьте код из Storage.";return;}
        field.Visible=paste.Visible=invite.Visible=remove.Visible=settings.Visible=false;
        art.Idle();active=new CancellationTokenSource();
        DashboardLayout(false);
        var token=active.Token;
        connect.Top=(int)Math.Round(ClientSize.Height*380.0/502);
        remove.Enabled=false;
        connect.Text="Отменить";
        string mount=RandomId(),message="Диск отключён.";
        Profile p=null;bool fresh=!File.Exists(FileName),paired=false,retry=false;
        restoring=afterWake;
        try {
            Record(afterWake?DriveEvent.WakeRequest:DriveEvent.RequestStarted);
            state.Text=afterWake?"Восстанавливаем связь с KVM…":"Связываемся с Guard…";
            p=fresh?await Pair(mount):LoadProfile();
            kvmHost=new Uri(p.endpoint).IdnHost;
            token.ThrowIfCancellationRequested();
            var info=await InitialStatus(p,mount,afterWake,token);
            token.ThrowIfCancellationRequested();
            var action=DriveWake.ActionFor(afterWake,fresh,info.remembered,info.pending);
            if(action==null){
                Record(DriveEvent.TrustRequired);
                message=info.pending?"На KVM уже есть запрос.":"Выберите «Запомнить ПК» на KVM.";
                return;
            }
            if(!fresh&&!info.tpm_required)throw new InvalidOperationException("Подключите ноутбук заново для проверки TPM.");
            if(!fresh&&info.tpm_required){
                state.Text="Проверяем TPM…";
                if(!info.ek_verified){
                    if(afterWake)throw new InvalidOperationException("Откройте Tid Drive для проверки TPM.");
                    state.Text="Подтвердите проверку TPM в Windows.";
                    await Factory(p,mount);
                    token.ThrowIfCancellationRequested();
                }
                await Attest(p,mount,false);
                token.ThrowIfCancellationRequested();
            }
            if (info.mode!=p.mode) {p.mode=info.mode;if(!fresh)Save(p);}
            if(p.mode!="confirm")throw new InvalidOperationException("Обновите Guard и подтвердите вход на KVM.");
            var deadline=DateTime.UtcNow.AddSeconds(60);
            string expectedCode=null;
            if(action=="restore")Record(DriveEvent.SilentRestore);
            while (true) {
                token.ThrowIfCancellationRequested();
                var result=await Request(p,action,mount);
                token.ThrowIfCancellationRequested();
                if(action=="restore"&&(result.wait||!result.remembered))
                    throw new InvalidOperationException("KVM не разрешила автоподключение.");
                if(result.expired)throw new TimeoutException();
                if (!result.wait) break;
                if(expectedCode==null&&!fresh)Record(DriveEvent.WaitingForApproval);
                if(result.approval_until>0){
                    long left=Math.Max(0,Math.Min(60,result.approval_until-result.server_time));
                    deadline=DateTime.UtcNow.AddSeconds(left);art.Countdown(left);
                }
                if(!fresh){
                    if(!Regex.IsMatch(result.code??"", @"\A[0-9]{6}\z"))
                        throw new InvalidOperationException("Обновите KVM для сверки кода.");
                    if(expectedCode!=null && result.code!=expectedCode)
                        throw new InvalidOperationException("Код изменился. Повторите запрос.");
                    expectedCode=result.code;
                    art.Match(result.code.Substring(0,3)+" "+result.code.Substring(3));
                    title.Text="Сверьте код";
                    state.Text="Цифры совпадают? Подтвердите вход на KVM.";
                }
                if (DateTime.UtcNow>=deadline) throw new TimeoutException();
                await Task.Delay(1200,token);
            }
            token.ThrowIfCancellationRequested();
            if(fresh){Save(p);paired=true;}
            art.Idle();title.Text="Tid Drive";
            state.Text="Подключаем диск…";
            string letter=Letter();
            worker=StartDrive(p,mount,letter);
            for (int i=0;i<80 && !worker.HasExited && !Directory.Exists(letter+"\\");i++) await Task.Delay(250,token);
            token.ThrowIfCancellationRequested();
            if (worker.HasExited || !Directory.Exists(letter+"\\")) {
                Record(DriveEvent.WorkerStartFailed);
                // A network timeout can occur between attestation and the first S3 read.
                // Check reachability before treating this as a persistent driver error.
                if(afterWake){
                    await Request(p,"status",mount);
                    token.ThrowIfCancellationRequested();
                }
                throw new InvalidOperationException("Диск недоступен. Проверьте WinFsp и права в Guard.");
            }
            connect.Text="Отключить"; title.Text="Диск "+letter;
            state.Text="Диск "+letter+" подключён. Дождитесь окончания копирования перед выходом или блокировкой.";
            mapped=letter;lastMounted=DateTimeOffset.UtcNow;RecordState(DriveEvent.Mounted);
            restoring=false;wake.ResetDelay();
            state.Text="Диск подключён";DashboardLayout(true);Hide();
            if(!afterWake)try{Process.Start("explorer.exe",letter+"\\");}
            catch(System.ComponentModel.Win32Exception){Reveal();state.Text="Диск подключён. Откройте его в Проводнике.";}
            while (!worker.HasExited) {
                await Task.Delay(15000,token);
                if(!HasDrive()){RecordState(DriveEvent.DriveMissing);message="Диск недоступен в Windows.";retry=true;break;}
                Reply status=await DriveWake.ReadHeartbeat(
                    ()=>Request(p,"status",mount),
                    ()=>wake.Awake && !quitting && mapped==letter && worker!=null && !worker.HasExited && HasDrive(),
                    ct=>{RecordState(DriveEvent.HeartbeatRetry);return Task.Delay(1500,ct);},token);
                token.ThrowIfCancellationRequested();
                if(status==null){
                    bool present=HasDrive();
                    RecordState(present?DriveEvent.NoResponse:DriveEvent.DriveMissing);
                    message=present?"Нет ответа от KVM.":"Диск недоступен в Windows.";
                    retry=true;break;
                }
                if (!status.ek_verified || !status.tpm_verified || status.mode!=p.mode || status.wait) {
                    if(status.remembered && status.ek_verified && status.tpm_required && !status.wait && status.mode==p.mode){
                        retry=true;message="Обновляем подключение.";
                    }else{Record(DriveEvent.ApprovalRequired);message="Проверьте доступ на KVM.";}
                    break;
                }
                if(status.renew&&status.remembered){
                    await Attest(p,mount,false);
                    token.ThrowIfCancellationRequested();
                    Record(DriveEvent.Renewed);
                }
            }
            if(worker.HasExited&&!token.IsCancellationRequested){Record(DriveEvent.WorkerExited);message="Диск отключён. Процесс диска завершился.";retry=true;}
        } catch (OperationCanceledException) {
              if(!token.IsCancellationRequested){Record(DriveEvent.RequestTimeout);message="KVM не ответила вовремя.";retry=true;}
          }
          catch (HttpRequestException) {Record(DriveEvent.NoResponse);message="Нет связи с KVM. Проверьте сеть.";retry=true;}
          catch (System.ComponentModel.Win32Exception e) {Record(DriveEvent.RequestFailed);message=e.NativeErrorCode==1223?"Проверка TPM отменена.":"Не удалось запустить компонент Windows."; }
          catch (CryptographicException) { Record(DriveEvent.TpmFailed);message="Не удалось подтвердить TPM Pluton."; }
          catch (TimeoutException) { Record(DriveEvent.ApprovalExpired);message="Время подтверждения истекло. Повторите запрос."; }
          catch (InvalidOperationException e) { Record(DriveEvent.RequestFailed);message=art.Expired?"Время подтверждения истекло. Повторите запрос.":e.Message; }
          catch (Exception) {Record(DriveEvent.RequestFailed);message="Не удалось подключиться. Проверьте адрес, сеть и права."; }
        finally {
            restoring=false;
            if(retry && (afterWake||mapped!=null) && !token.IsCancellationRequested && stopReason==null &&
                    !quitting && !IsDisposed && wake.Awake && Option(3) && File.Exists(FileName)){
                wakeTimer.Interval=wake.RetryDelay();
                wakeTimer.Start();
                Record(DriveEvent.RetryScheduled);
                message="Восстанавливаем подключение…";
            }
            if(stopReason!=null)message=stopReason;
            if(mapped!=null)RecordState(DriveEvent.Disconnected);
            Stop();
            mapped=null;probe="";
            lastDriveState=message;
            if (worker!=null) {worker.Dispose();worker=null;}
            if (p!=null){
                if(fresh&&!paired)DiscardAttempt(p,mount);
                else CloseMount(p,mount);
            }
            active.Dispose();
            active=null;
            if(!IsDisposed&&!quitting){
                if(message.StartsWith("Время подтверждения"))ShowExpiry(fresh&&!paired);
                else {ResetUI();state.Text=message;}
                if(!afterWake&&!Visible&&!wake.Pending&&stopReason==null&&tray!=null)
                    tray.ShowBalloonTip(4500,"Tid Drive",message,ToolTipIcon.Info);
            }
        }
    }
    [STAThread]
    public static int Main(string[] args) {
        if(args.Length==2&&args[0]=="--activate-pluton")return Helper(args[1]);
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
        if(args.Length==1&&args[0]=="--check-factory"){
            try{
                Factory(LoadProfile(),RandomId()).GetAwaiter().GetResult();
                Console.WriteLine("TPM factory proof verified.");
                return 0;
            }catch(Exception e){
                Console.Error.WriteLine("TPM factory proof NOT confirmed ("+e.GetType().Name+" 0x"+e.HResult.ToString("X8")+").");
                return 1;
            }
        }
        if(args.Length==1&&(args[0]=="--tpm-enroll"||args[0]=="--check-tpm")){
            try {
                Console.WriteLine(Attest(LoadProfile(),RandomId(),args[0]=="--tpm-enroll").GetAwaiter().GetResult());
                return 0;
            }catch(Exception e){
                Console.Error.WriteLine("TPM check failed ("+e.GetType().Name+").");
                return 1;
            }
        }
        if (args.Length==1 && args[0]=="--lease") {
            try {return Lease();} catch {return 1;}
        }
        bool first;
        using (var mutex=new Mutex(true,@"Local\TID-Drive-User",out first)) {
            using(var signal=new EventWaitHandle(false,EventResetMode.AutoReset,@"Local\TidDriveShow")){
                if(!first){if(!args.Contains("--tray"))signal.Set();return 0;}
                try{SetProcessDpiAwarenessContext(new IntPtr(-4));}catch{}
                Application.EnableVisualStyles();
                var form=new TIDDrive();
                using(var timer=new System.Windows.Forms.Timer{Interval=400}){
                    timer.Tick+=delegate{if(signal.WaitOne(0))form.Reveal();};
                    timer.Start();
                    if(!Installer && args.Contains("--tray") && File.Exists(FileName)){
                        // The startup task may run with SW_HIDE. Start the message pump
                        // and the drive independently of the first visible window.
                        form.FormClosed+=delegate{Application.ExitThread();};
                        var handle=form.Handle;
                        form.BeginInvoke((Action)delegate{
                            Record(DriveEvent.TrayReady);
                            form.AutoConnect();
                        });
                        Application.Run();
                    }else{
                        if(!Installer)form.Shown+=delegate{form.AutoConnect();};
                        Application.Run(form);
                    }
                }
            }
        }
        return 0;
    }
}

#endif
sealed class CodeField : Panel {
    public CodeField(){DoubleBuffered=true;}
    protected override void OnPaint(PaintEventArgs e) {
        var g=e.Graphics;
        g.SmoothingMode=SmoothingMode.AntiAlias;
        int d=Height/2;
        using(var path=new GraphicsPath())
        using(var fill=new SolidBrush(Color.FromArgb(30,33,39)))
        using(var border=new Pen(Color.FromArgb(65,68,74))){
            path.AddArc(1,1,d,d,180,90);path.AddArc(Width-d-2,1,d,d,270,90);
            path.AddArc(Width-d-2,Height-d-2,d,d,0,90);path.AddArc(1,Height-d-2,d,d,90,90);path.CloseFigure();
            g.FillPath(fill,path);g.DrawPath(border,path);
        }
    }
}
sealed class DriveLabel : Label {
    public DriveLabel(){DoubleBuffered=true;}
    protected override void OnPaint(PaintEventArgs e) {
        e.Graphics.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        using(var brush=new SolidBrush(ForeColor))
        using(var fmt=new StringFormat{Alignment=StringAlignment.Center,
            LineAlignment=TextAlign==ContentAlignment.MiddleCenter?StringAlignment.Center:StringAlignment.Near}){
            e.Graphics.DrawString(Text,Font,brush,ClientRectangle,fmt);
        }
    }
}
sealed class ActionKey : Button {
    public bool Selected,EnabledOption=false;
    public int Glyph=-1;
    readonly bool primary;
    public ActionKey(int x,int y,int width,bool main){
        primary=main;SetBounds(x,y,width,48);
        FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;
        Cursor=Cursors.Hand;DoubleBuffered=true;Font=new Font("Segoe UI Semibold",10.5f);
    }
    protected override void OnPaint(PaintEventArgs e) {
        var g=e.Graphics;g.Clear(Parent.BackColor);g.SmoothingMode=SmoothingMode.AntiAlias;
        int d=Math.Min(Height-2,Height/2);
        bool over=ClientRectangle.Contains(PointToClient(MousePosition));
        using(var path=new GraphicsPath()){
            path.AddArc(1,1,d,d,180,90);path.AddArc(Width-d-2,1,d,d,270,90);
            path.AddArc(Width-d-2,Height-d-2,d,d,0,90);path.AddArc(1,Height-d-2,d,d,90,90);path.CloseFigure();
            using(var bg=new SolidBrush(!Enabled?Color.Gray:primary?(over?Color.Gainsboro:Color.White):(over?Color.FromArgb(40,40,44):Color.FromArgb(24,24,27))))g.FillPath(bg,path);
            using(var border=new Pen(Selected||(Focused&&ShowFocusCues)?Color.White:primary?Color.Transparent:Color.FromArgb(51,51,55),Math.Max(1,Height/48f)))g.DrawPath(border,path);
        }
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        float z=Height/48f;
        var rect=new RectangleF(0,0,Width,Height);
        if(Glyph>=0){
            var saved=g.Save();
            g.ScaleTransform(z,z);
            if(Glyph>=2){
                using(var track=new Pen(EnabledOption?Color.White:Color.FromArgb(80,80,86),17)){
                    track.StartCap=track.EndCap=LineCap.Round;
                    g.DrawLine(track,160,24,175,24);
                }
                g.FillEllipse(EnabledOption?Brushes.Black:Brushes.White,EnabledOption?169:154,18,12,12);
                rect=new RectangleF(14*z,0,134*z,Height);
            }else{
                using(var pen=new Pen(Color.Gainsboro,1.55f)){
                    pen.StartCap=pen.EndCap=LineCap.Round;
                    if(Glyph==0){
                        g.DrawArc(pen,13,16,19,19,223,94);g.DrawArc(pen,17,21,11,11,225,90);
                        g.FillEllipse(Brushes.White,21,28,3,3);
                    }else{
                        g.DrawArc(pen,18,15,10,14,180,180);g.DrawRectangle(pen,15,22,16,11);
                        g.DrawLine(pen,23,26,23,29);
                    }
                }
                rect=new RectangleF(42*z,0,150*z,Height);
            }
            g.Restore(saved);
        }
        using(var format=new StringFormat{Alignment=Glyph<0?StringAlignment.Center:StringAlignment.Near,
                LineAlignment=StringAlignment.Center,FormatFlags=StringFormatFlags.NoWrap,Trimming=StringTrimming.EllipsisCharacter})
            g.DrawString(Text,Font,primary?Brushes.Black:Brushes.White,rect,format);
    }
}
sealed class CloseKey : Button {
    public CloseKey(){
        SetBounds(411,8,40,40);
        TabStop=false;FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;
        Cursor=Cursors.Hand;DoubleBuffered=true;AccessibleName="Закрыть";
    }
    protected override void OnPaint(PaintEventArgs e){
        Graphics g=e.Graphics;g.Clear(Parent.BackColor);g.SmoothingMode=SmoothingMode.AntiAlias;
        if(ClientRectangle.Contains(PointToClient(MousePosition)))
            using(var bg=new SolidBrush(Color.FromArgb(43,46,53)))g.FillEllipse(bg,2,2,Width-4,Height-4);
        g.ScaleTransform(Width/40f,Height/40f);
        using(var line=new Pen(Color.FromArgb(206,211,219),1.6f)){
            g.DrawLine(line,14,14,26,26);g.DrawLine(line,26,14,14,26);
        }
    }
}

sealed class DeviceArt : Control {
    readonly System.Windows.Forms.Timer pulse=new System.Windows.Forms.Timer{Interval=33};
    readonly Stopwatch clock=Stopwatch.StartNew();
    readonly Bitmap model;
    int progress=-1;
    double end=-1,shown;
    string digits="";
    public void Match(string value){digits=value;Invalidate();}
    public bool Expired {get{return end>=0&&clock.Elapsed.TotalSeconds>=end;}}
    Control live;
    public Action<string> Action;
    Action<string> send;
    string last;
    public void Sync(bool on,int n,bool startup,bool ask,string status){
        last="window.driveState("+String.Join(",",on.ToString().ToLowerInvariant(),n.ToString(),startup.ToString().ToLowerInvariant(),ask.ToString().ToLowerInvariant(),"'"+status+"'")+")";
        if(send!=null)send(last);
    }
    public void LiveModel(){
        if(live!=null||IsDisposed)return;
        try{OfflineModel.Init();OfflineModel.Open(this,delegate(string msg){if(Action!=null)Action(msg);},delegate(Control modelView,Action<string> dispatch){
            if(IsDisposed){modelView.Dispose();return;}
            send=dispatch;if(last!=null)send(last);live=modelView;live.Visible=end<0&&progress<0;
        });}catch{ /* Keep the native LCD when Edge is unavailable. */ }
    }
    public DeviceArt(){
        SetBounds(16,45,430,190);DoubleBuffered=true;TabStop=false;
        using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("Housing.png"))
        using(var image=Image.FromStream(stream))model=new Bitmap(image);
        pulse.Tick+=delegate{
            shown+=.15*(Math.Max(0,progress)-shown);
            if(end>=0){if(Expired)pulse.Stop();}
            else if(Math.Abs(progress-shown)<.2||progress<0)pulse.Stop();
            Invalidate();
        };
    }
    public void Idle(){if(live!=null)live.Visible=true;digits="";end=-1;progress=-1;shown=0;pulse.Stop();Invalidate();}
    public void Progress(int value){if(live!=null)live.Visible=false;end=-1;progress=value;pulse.Start();Invalidate();}
    public void Countdown(long seconds){
        if(live!=null)live.Visible=false;
        double next=clock.Elapsed.TotalSeconds+Math.Min(60,Math.Max(0,seconds));
        if(end<0||next<end)end=next;
        progress=-1;pulse.Start();Invalidate();
    }
    protected override void Dispose(bool disposing){if(disposing){pulse.Dispose();model.Dispose();}base.Dispose(disposing);}
    protected override void OnPaint(PaintEventArgs e) {
        var g=e.Graphics;
        g.ScaleTransform(Width/430f,Height/190f);
        g.SmoothingMode=SmoothingMode.AntiAlias;
        g.InterpolationMode=InterpolationMode.HighQualityBicubic;
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        g.DrawImage(model,new Rectangle(20,0,390,190),new Rectangle(0,235,960,467),GraphicsUnit.Pixel);
        var ink=Color.Black;
        foreach(Rectangle rect in new[]{new Rectangle(0,0,430,16),new Rectangle(0,167,430,23),new Rectangle(19,0,22,190),new Rectangle(389,0,22,190)}){
            bool first=rect.X<20&&rect.Y==0;
            using(var fade=new LinearGradientBrush(rect,first?ink:Color.FromArgb(0,ink),first?Color.FromArgb(0,ink):ink,rect.Width>rect.Height?90f:0f)){
                fade.WrapMode=WrapMode.TileFlipXY;
                g.FillRectangle(fade,rect);
            }
        }
        bool timer=end>=0;
        double secs=timer?Math.Max(0,end-clock.Elapsed.TotalSeconds):0;
        int n=(int)Math.Ceiling(secs);
        string label=timer?String.Format("{0:00}:{1:00}",n/60,n%60):progress>=0?progress+"%":"TID";
        if(timer&&digits.Length>0&&n>0)label=digits;
        string caption=timer?(n==0?"":digits.Length>0?String.Format("{0:00}:{1:00}",n/60,n%60):"ПОДТВЕРЖДЕНИЕ"):progress>=0?"УСТАНОВКА":"D R I V E";
#if TID_HOST
        if(!timer&&progress<0)caption="H O S T";
#endif
        using(var face=new Font("Segoe UI Semibold",timer?25:progress>=0?27:30,GraphicsUnit.Pixel))
        using(var small=new Font("Segoe UI Semibold",9,GraphicsUnit.Pixel))
        using(var align=new StringFormat{Alignment=StringAlignment.Center,LineAlignment=StringAlignment.Center}){
            g.DrawString(label,face,Brushes.White,161,timer?(n==0?100:92):94,align);
            using(var seconds=new Font("Segoe UI Semibold",15,GraphicsUnit.Pixel))
                g.DrawString(caption,timer&&digits.Length>0?seconds:small,Brushes.LightGray,161,timer?128:119,align);
        }
        if(timer){
            if(n==0)g.TranslateTransform(0,8);
            using(var path=new GraphicsPath())
            using(var track=new Pen(Color.FromArgb(52,56,62),1.6f))
            using(var line=new Pen(n<11?Color.SandyBrown:Color.FromArgb(213,231,255),1.6f)){
                path.AddArc(84,69,22,22,180,90);path.AddArc(216,69,22,22,270,90);
                path.AddArc(216,93,22,22,0,90);path.AddArc(84,93,22,22,90,90);path.CloseFigure();
                g.DrawPath(track,path);
                double perimeter=2*(154+46-44)+22*Math.PI;
                line.DashPattern=new[]{(float)Math.Max(.01,perimeter*secs/60/line.Width),300f};
                if(secs>0)g.DrawPath(line,path);
            }
        }else if(progress>=0){
            using(var track=new Pen(Color.FromArgb(52,56,62),3))
            using(var value=new Pen(timer&&n<11?Color.SandyBrown:Color.FromArgb(190,221,255),3)){
                value.StartCap=value.EndCap=LineCap.Round;
                g.DrawLine(track,87,136,227,136);
                g.DrawLine(value,87,136,87+140*(float)(timer?secs/60:shown/100),136);
            }
        }
    }
}

static class OfflineModel {
    // All callers must resolve WebView2.Core to one assembly identity, including
    // WinForms loading the type used by EnsureCoreWebView2Async.
    static readonly Dictionary<string,Assembly> modules=new Dictionary<string,Assembly>();
    static string folder;
    static byte[] Embedded(string name){
        using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        using(var raw=new MemoryStream()){stream.CopyTo(raw);return raw.ToArray();}
    }
    public static void Init(){
        if(folder!=null)return;
        AppDomain.CurrentDomain.AssemblyResolve+=delegate(object sender,ResolveEventArgs args){
            string name=new AssemblyName(args.Name).Name;
            if(name!="Microsoft.Web.WebView2.WinForms"&&name!="Microsoft.Web.WebView2.Core")return null;
            lock(modules){
                Assembly module;
                if(!modules.TryGetValue(name,out module)){
                    module=Assembly.Load(Embedded(name+".dll"));
                    modules.Add(name,module);
                }
                return module;
            }
        };
        folder=Path.Combine(Path.GetTempPath(),"TidModel-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        string file=Path.Combine(folder,"WebView2Loader.dll");
        using(var fs=new FileStream(file,FileMode.CreateNew,FileAccess.Write)){
            var data=Embedded("WebView2Loader.dll");fs.Write(data,0,data.Length);
        }
        AppDomain.CurrentDomain.ProcessExit+=delegate{try{File.Delete(file);Directory.Delete(folder);}catch{}};
    }
    [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
    public static async void Open(Control parent,Action<string> receive,Action<Control,Action<string>> ready){
        Microsoft.Web.WebView2.WinForms.WebView2 view=null;
        try{
            Microsoft.Web.WebView2.Core.CoreWebView2Environment.SetLoaderDllFolderPath(folder);
            var env=await Microsoft.Web.WebView2.Core.CoreWebView2Environment.CreateAsync(null,
              Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"TID Guard","Art"));
            if(parent.IsDisposed)return;
            view=new Microsoft.Web.WebView2.WinForms.WebView2{Dock=DockStyle.Fill,DefaultBackgroundColor=Color.Black,TabStop=false};
            parent.Controls.Add(view);view.Visible=false;
            await view.EnsureCoreWebView2Async(env);
            var web=view.CoreWebView2;
            web.Settings.AreDevToolsEnabled=web.Settings.AreDefaultContextMenusEnabled=false;
            web.Settings.IsWebMessageEnabled=true;
            web.Settings.IsZoomControlEnabled=web.Settings.AreBrowserAcceleratorKeysEnabled=false;
            bool initial=true;
            web.NavigationStarting+=delegate(object s,Microsoft.Web.WebView2.Core.CoreWebView2NavigationStartingEventArgs e){
                e.Cancel=!initial||(!e.Uri.StartsWith("data:text/html",StringComparison.Ordinal)&&e.Uri!="about:blank");
                initial=false;
            };
            web.NewWindowRequested+=delegate(object s,Microsoft.Web.WebView2.Core.CoreWebView2NewWindowRequestedEventArgs e){e.Handled=true;};
            var source=Encoding.UTF8.GetString(Embedded("model.js"));
#if TID_HOST
            source="window.tidHost=true;"+source;
#endif
            string html=@"<!doctype html><meta charset=utf-8><meta http-equiv='Content-Security-Policy' content=""default-src 'none'; script-src 'unsafe-inline';style-src 'unsafe-inline';img-src data:""><style>
html,body,.tid-cinema{width:100%;height:100%;overflow:hidden;margin:0;background:#000}
.tid-cinema{touch-action:none;cursor:grab;outline:none}
canvas{width:95%;aspect-ratio:16/9;position:absolute;top:50%;left:50%;transform:translate(-50%,-50%)}
</style><canvas></canvas><script type=module>"+source+"</script>";
            web.WebMessageReceived+=delegate(object s,Microsoft.Web.WebView2.Core.CoreWebView2WebMessageReceivedEventArgs e){
                if(!parent.IsDisposed&&e.Source=="about:blank")receive(e.TryGetWebMessageAsString());
            };
            web.NavigationCompleted+=delegate(object s,Microsoft.Web.WebView2.Core.CoreWebView2NavigationCompletedEventArgs e){
                if(e.IsSuccess&&!parent.IsDisposed)ready(view,async delegate(string cmd){try{await web.ExecuteScriptAsync(cmd);}catch(ObjectDisposedException){}catch(InvalidOperationException){}});
            };
            web.NavigateToString(html);
        }catch{if(view!=null)view.Dispose();}
    }
}
