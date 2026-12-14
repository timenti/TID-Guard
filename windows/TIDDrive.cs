// Visible, per-user Explorer client. The private key stays in the Windows platform provider.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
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
using Windows.Security.Credentials.UI;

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
        public bool wait;
    }
    #pragma warning restore 0649
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string FileName = Path.Combine(Root, "device.dpapi");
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
    static async Task<Reply> Request(Profile p,string action,string mount,string ticket=null) {
        long stamp=DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        string nonce=RandomId();
        string message=String.Join("|","TID1",action,p.id,mount,nonce,stamp.ToString(),p.mode);
        var body=new Dictionary<string,object> {
            {"id",p.id},{"stamp",stamp},{"action",action},{"mode",p.mode},{"nonce",nonce},{"mount",mount}
        };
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
            if (!result.IsSuccessStatusCode) throw new InvalidOperationException("Guard отклонил запрос. Проверьте права и время на устройстве.");
            return Json.Deserialize<Reply>(await result.Content.ReadAsStringAsync().ConfigureAwait(false));
        }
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
        var used=DriveInfo.GetDrives().Select(d=>d.Name.Substring(0,2)).ToArray();
        return "KZYXWVUTSRQPONML".Select(c=>c+":").First(s=>!used.Contains(s));
    }
    static Process StartDrive(Profile p,string mount,string drive) {
        string ini=Path.Combine(Root,"provider.ini");
        // The Windows AWS SDK process launcher misparses a quoted path with spaces.
        // Set the protected installation directory explicitly and avoid PATH lookup.
        File.WriteAllText(ini,"[tid]\ncredential_process = .\\TIDDrive.exe --lease\n", new UTF8Encoding(false));
        string args="mount \":s3:kvm/Portable KVM\" "+drive+@" --config NUL --network-mode --volname \\TID-Guard\KVM "+
            "--s3-provider Other --s3-profile tid --s3-env-auth --s3-endpoint "+p.endpoint+" --s3-region "+p.region+
            " --s3-force-path-style --s3-directory-markers --s3-no-check-bucket --s3-sign-accept-encoding=false"+
            " --header-upload \"X-Amz-Meta-Nanokvm-Write-Policy: versioned-v1\" --vfs-cache-mode off --dir-cache-time 5s --no-console";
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
    readonly Label state=new Label {Left=24,Top=73,Width=466,Height=57};
    readonly TextBox invite=new TextBox {Left=24,Top=135,Width=460,MaxLength=4096,UseSystemPasswordChar=true};
    readonly Button connect=new Button {Left=24,Top=190,Width=223,Height=48,Text="Подключить"};
    readonly Button remove=new Button {Left=260,Top=190,Width=224,Height=48,Text="Забыть устройство"};
    CancellationTokenSource active;
    Process worker;
    public TIDDrive() {
        Text="TID Drive";
        ClientSize=new Size(508,265);
        Font=new Font("Segoe UI",10);
        StartPosition=FormStartPosition.CenterScreen;
        FormBorderStyle=FormBorderStyle.FixedSingle;
        MaximizeBox=false;
        Controls.AddRange(new Control[]{new Label{Left=22,Top=16,Width=460,Height=50,Text="TID  /  Удалённый диск",Font=new Font("Segoe UI Semibold",18)},state,invite,connect,remove});
        connect.Click+=async delegate {await Toggle();};
        remove.Click+=delegate {
            if (MessageBox.Show("Удалить локальную привязку? Отзовите доступ также на KVM.",Text,MessageBoxButtons.YesNo)!=DialogResult.Yes) return;
            try {
                var p=LoadProfile();
                if (CngKey.Exists("TID-"+p.id,Platform)) using (var key=CngKey.Open("TID-"+p.id,Platform)) key.Delete();
                File.Delete(FileName);
                ResetUI();
            } catch { state.Text="Не удалось удалить локальную привязку."; }
        };
        SystemEvents.SessionSwitch+=OnSwitch;
        FormClosing+=delegate {Stop();SystemEvents.SessionSwitch-=OnSwitch;};
        ResetUI();
        Shown+=async delegate {
            if (File.Exists(FileName)) try {if (LoadProfile().mode=="auto") await Toggle();} catch {state.Text="Не удалось прочитать профиль Windows.";}
        };
    }
    void ResetUI() {
        connect.Text="Подключить";
        remove.Enabled=File.Exists(FileName);
        invite.Visible=!remove.Enabled;
        state.Text=remove.Enabled?"Устройство сохранено.":"Вставьте строку из Storage → S3 → Добавить ноутбук.";
    }
    void OnSwitch(object source,SessionSwitchEventArgs e) {
        if (e.Reason==SessionSwitchReason.SessionLock || e.Reason==SessionSwitchReason.RemoteDisconnect ||
            e.Reason==SessionSwitchReason.ConsoleDisconnect || e.Reason==SessionSwitchReason.SessionLogoff)
            BeginInvoke((Action)Stop);
    }
    void Stop() {
        if (active!=null) active.Cancel();
        if (worker!=null && !worker.HasExited) try {worker.Kill();} catch (InvalidOperationException) {}
    }
    async Task<Profile> Pair(string mount) {
        var data=Json.Deserialize<Invitation>(invite.Text);
        invite.Clear();
        Uri uri;
        if (data==null || !Uri.TryCreate(data.endpoint,UriKind.Absolute,out uri) || uri.Scheme!="https" ||
            uri.UserInfo!="" || uri.PathAndQuery!="/" || uri.Fragment!="" ||
            !Regex.IsMatch(data.id??"","\\A[a-f0-9]{32}\\z") || !Regex.IsMatch(data.ticket??"","\\A[A-Za-z0-9_-]{43}\\z") ||
            !Regex.IsMatch(data.region??"","\\A[a-z0-9-]{1,48}\\z") || !new[]{"hello","confirm","auto"}.Contains(data.mode))
            throw new InvalidOperationException("Проверьте строку подключения.");
        if (MessageBox.Show("Это адрес вашей KVM?\n"+uri.Authority,Text,MessageBoxButtons.YesNo)!=DialogResult.Yes)
            throw new OperationCanceledException();
        var p=new Profile {id=data.id,endpoint=uri.GetLeftPart(UriPartial.Authority),region=data.region,mode=data.mode};
        var args=new CngKeyCreationParameters {Provider=Platform,ExportPolicy=CngExportPolicies.None,KeyUsage=CngKeyUsages.Signing};
        args.Parameters.Add(new CngProperty("Length",BitConverter.GetBytes(2048),CngPropertyOptions.None));
        using (var key=CngKey.Create(CngAlgorithm.Rsa,"TID-"+p.id,args)) {
            try {
                var reply=await Request(p,"pair",mount,data.ticket);
                if (!Regex.IsMatch(reply.code??"","^[0-9]{6}$")) throw new InvalidOperationException("Нет кода подтверждения.");
                state.Text="Код "+reply.code+"   ·   Сверьте на экране KVM и подтвердите свайпом.";
                Save(p);
                invite.Visible=false;
            } catch { key.Delete(); throw; }
        }
        return p;
    }
    static async void CloseMount(Profile p,string mount) {
        try {await Request(p,"close",mount);} catch (Exception) { /* leases expire independently */ }
    }
    async Task Toggle() {
        if (active!=null) {Stop();return;}
        active=new CancellationTokenSource();
        var token=active.Token;
        remove.Enabled=false;
        connect.Text="Отключить";
        string mount=RandomId(),message="Диск отключён.";
        Profile p=null;
        try {
            state.Text="Связываемся с Guard…";
            bool fresh=!File.Exists(FileName);
            p=fresh?await Pair(mount):LoadProfile();
            token.ThrowIfCancellationRequested();
            var info=await Request(p,"status",mount);
            if (info.mode!=p.mode) {p.mode=info.mode;Save(p);}
            if (p.mode=="hello") {
                var verifier=UserConsentVerifier.RequestVerificationAsync("Открыть TID Drive");
                while (verifier.Status==Windows.Foundation.AsyncStatus.Started) await Task.Delay(150,token);
                if (verifier.Status!=Windows.Foundation.AsyncStatus.Completed || verifier.GetResults()!=UserConsentVerificationResult.Verified)
                    throw new InvalidOperationException("Windows Hello не подтвердил вход.");
            }
            var deadline=DateTime.UtcNow.AddSeconds(170);
            while (true) {
                token.ThrowIfCancellationRequested();
                var result=await Request(p,"open",mount);
                if (!result.wait) break;
                if (!fresh) state.Text="Подтвердите доступ на KVM в разделе «Устройства».";
                if (DateTime.UtcNow>=deadline) throw new InvalidOperationException("Время ожидания истекло.");
                await Task.Delay(2500,token);
            }
            token.ThrowIfCancellationRequested();
            state.Text="Подключаем диск…";
            string letter=Letter();
            worker=StartDrive(p,mount,letter);
            for (int i=0;i<80 && !worker.HasExited && !Directory.Exists(letter+"\\");i++) await Task.Delay(250,token);
            if (worker.HasExited || !Directory.Exists(letter+"\\")) throw new InvalidOperationException("Диск недоступен. Проверьте WinFsp и права в Guard.");
            state.Text="Диск "+letter+" подключён. Дождитесь окончания копирования перед выходом или блокировкой.";
            Process.Start("explorer.exe",letter+"\\");
            while (!worker.HasExited) {
                await Task.Delay(15000,token);
                var status=await Request(p,"status",mount);
                if (status.mode!=p.mode || status.wait) break;
            }
        } catch (OperationCanceledException) { message="Подключение остановлено."; }
          catch (CryptographicException) { message="Требуется доступный TPM с поддержкой RSA 2048."; }
          catch (InvalidOperationException e) { message=e.Message; }
          catch (Exception) { message="Не удалось подключиться. Проверьте адрес, сеть и права."; }
        finally {
            Stop();
            if (worker!=null) {worker.Dispose();worker=null;}
            if (p!=null) CloseMount(p,mount);
            active.Dispose();
            active=null;
            ResetUI();
            state.Text=message;
        }
    }
    [STAThread]
    public static int Main(string[] args) {
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
        if (args.Length==1 && args[0]=="--lease") {
            try {return Lease();} catch {return 1;}
        }
        bool first;
        using (var mutex=new Mutex(true,@"Local\TID-Drive-User",out first)) {
            if (!first) return 1;
            Application.EnableVisualStyles();
            Application.Run(new TIDDrive());
        }
        return 0;
    }
}
