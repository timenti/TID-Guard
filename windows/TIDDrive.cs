// Visible, per-user Explorer client. The private key stays in the Windows platform provider.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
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
using Windows.Security.Credentials.UI;

[assembly: AssemblyTitle("TID Drive")]
[assembly: AssemblyVersion("0.5.5.0")]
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
    static readonly string Target=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"TID Guard","Remote","TIDDrive.exe");
    static readonly bool Installer=!String.Equals(Application.ExecutablePath,Target,StringComparison.OrdinalIgnoreCase);
    readonly Label state=new Label {Left=24,Top=244,Width=414,Height=78,TextAlign=ContentAlignment.TopCenter,ForeColor=Color.FromArgb(188,196,208)};
    readonly Label title=new Label {Left=12,Top=192,Width=438,Height=46,TextAlign=ContentAlignment.MiddleCenter,Font=new Font("Segoe UI Semibold",18)};
    readonly TextBox invite=new TextBox {Left=38,Top=333,Width=248,MaxLength=4096,UseSystemPasswordChar=true,BorderStyle=BorderStyle.None,ForeColor=Color.White,BackColor=Color.FromArgb(30,33,39)};
    readonly Button connect=new ActionKey(24,392,414,true);
    readonly Button remove=new ActionKey(24,328,414,false){Text="Забыть устройство"};
    readonly Button paste=new ActionKey(296,320,142,false){Text="Вставить код"};
    readonly Panel field=new Panel {Left=24,Top=320,Width=266,Height=48,BackColor=Color.FromArgb(30,33,39)};
    CancellationTokenSource active;
    Process worker;
    bool installing;
    public TIDDrive() : this(Installer) {}
    internal TIDDrive(bool setup) {
        Text="TID Drive";
        Font=new Font("Segoe UI",10.5f);
        BackColor=Color.FromArgb(14,15,18);
        ForeColor=Color.White;
        AutoScaleDimensions=new SizeF(96,96);
        AutoScaleMode=AutoScaleMode.Dpi;
        ClientSize=new Size(462,466);
        StartPosition=FormStartPosition.CenterScreen;
        FormBorderStyle=FormBorderStyle.FixedSingle;
        MaximizeBox=false;
        Controls.AddRange(new Control[]{new DeviceArt(),title,state,connect});
        if(setup){
            bool installed=File.Exists(Target);
            title.Text=installed?"Обновить TID Drive":"TID Drive";
            state.Text="Диск NanoKVM в Проводнике Windows.\nПрограмма загрузит rclone и при необходимости\nпредложит установить драйвер WinFsp.";
            connect.Text=installed?"Обновить":"Установить";
            connect.Top=336;
            ClientSize=new Size(462,412);
            connect.Click+=async delegate {await Install();};
            FormClosing+=delegate(object sender,FormClosingEventArgs e){if(installing && e.CloseReason==CloseReason.UserClosing)e.Cancel=true;};
            return;
        }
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
    async Task Install() {
        if(installing)return;
        installing=true;connect.Enabled=false;connect.Text="Установка…";
        string temp=Path.Combine(Path.GetTempPath(),"TID-"+RandomId());
        try {
            Directory.CreateDirectory(Path.Combine(temp,"Storage"));
            foreach(string name in new[]{"Remote-Drive.ps1","PortableKVM.Common.ps1","Install-PortableKVM.ps1"}) {
                string path=Path.Combine(temp,name=="Remote-Drive.ps1"?"":"Storage",name);
                using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
                using(var reader=new StreamReader(stream,Encoding.UTF8,true))
                    File.WriteAllText(path,reader.ReadToEnd(),new UTF8Encoding(true));
            }
            var start=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -ExecutionPolicy RemoteSigned -File \""+Path.Combine(temp,"Remote-Drive.ps1")+"\" -Install -Prebuilt \""+Application.ExecutablePath+"\"")
                {WorkingDirectory=temp,UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true};
            state.Text="Подготавливаем установку…";
            using(var child=Process.Start(start)) {
                string line;
                while((line=await child.StandardOutput.ReadLineAsync())!=null) {
                    if(line=="RCLONE")state.Text="Загружаем и проверяем rclone…";
                    if(line=="WINFSP")state.Text="Загружаем и проверяем WinFsp.\nЗавершите установку в окне драйвера.";
                }
                await Task.Run(()=>child.WaitForExit());
                if(child.ExitCode!=0||!File.Exists(Target))throw new IOException();
            }
            Process.Start(Target);installing=false;Close();
        } catch {
            state.Text="Проверьте интернет и установку WinFsp.\nЗакройте предыдущую версию TID Drive.\nЗапустите установщик без прав администратора.";
            connect.Text="Повторить";connect.Enabled=true;
        } finally {
            installing=false;
            try {Directory.Delete(temp,true);} catch(IOException){} catch(UnauthorizedAccessException){}
        }
    }
    void ResetUI() {
        connect.Text="Подключить";
        bool known=File.Exists(FileName);
        title.Text=known?"Мой диск":"Подключить диск";
        remove.Visible=remove.Enabled=known;
        field.Visible=paste.Visible=invite.Visible=!known;
        state.Text=known?"Устройство сохранено в Windows.":"Storage → Подключения → Диск в Проводнике\nНажмите «Получить код», затем «Скопировать код».";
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
        Invitation data;
        try {data=Json.Deserialize<Invitation>(invite.Text);}
        catch {throw new InvalidOperationException("Скопируйте полный код из Storage.");}
        finally {invite.Clear();}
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
                title.Text=reply.code.Substring(0,3)+"  "+reply.code.Substring(3);
                state.Text="Сверьте цифры на экране KVM в «Устройствах».\nПодтвердите подключение свайпом.";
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
        if(!File.Exists(FileName)&&String.IsNullOrWhiteSpace(invite.Text)){state.Text="Сначала вставьте код из Storage.";return;}
        field.Visible=paste.Visible=invite.Visible=remove.Visible=false;
        active=new CancellationTokenSource();
        var token=active.Token;
        remove.Enabled=false;
        connect.Text="Отменить";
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
            connect.Text="Отключить"; title.Text="Диск "+letter;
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
        using (var mutex=new Mutex(true,Installer?@"Local\TID-Drive-Setup":@"Local\TID-Drive-User",out first)) {
            if (!first) { MessageBox.Show("TID Drive уже запущен.","TID Drive");return 1;}
            Application.EnableVisualStyles();
            Application.Run(new TIDDrive());
        }
        return 0;
    }
}

sealed class ActionKey : Button {
    readonly bool primary;
    public ActionKey(int x,int y,int width,bool main){
        primary=main;SetBounds(x,y,width,48);
        FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;
        Cursor=Cursors.Hand;DoubleBuffered=true;Font=new Font("Segoe UI Semibold",10.5f);
    }
    protected override void OnPaint(PaintEventArgs e) {
        var g=e.Graphics;g.Clear(Parent.BackColor);g.SmoothingMode=SmoothingMode.AntiAlias;
        int d=Math.Min(Height-2,24);
        bool over=ClientRectangle.Contains(PointToClient(MousePosition));
        using(var path=new GraphicsPath()){
            path.AddArc(1,1,d,d,180,90);path.AddArc(Width-d-2,1,d,d,270,90);
            path.AddArc(Width-d-2,Height-d-2,d,d,0,90);path.AddArc(1,Height-d-2,d,d,90,90);path.CloseFigure();
            using(var bg=new SolidBrush(!Enabled?Color.Gray:primary?(over?Color.LightSteelBlue:Color.White):(over?Color.FromArgb(56,60,67):Color.FromArgb(36,39,45))))g.FillPath(bg,path);
            if(Focused&&ShowFocusCues)g.DrawPath(Pens.DodgerBlue,path);
        }
        TextRenderer.DrawText(g,Text,Font,ClientRectangle,primary?Color.Black:Color.White,TextFormatFlags.VerticalCenter|TextFormatFlags.HorizontalCenter);
    }
}
sealed class DeviceArt : Control {
    readonly System.Windows.Forms.Timer pulse=new System.Windows.Forms.Timer{Interval=40};
    readonly Stopwatch clock=Stopwatch.StartNew();
    public DeviceArt(){
        SetBounds(0,0,462,188);DoubleBuffered=true;TabStop=false;
        pulse.Tick+=delegate{if(clock.ElapsedMilliseconds>=1600)pulse.Stop();Invalidate();};
        pulse.Start();
    }
    protected override void Dispose(bool disposing){if(disposing)pulse.Dispose();base.Dispose(disposing);}
    protected override void OnPaint(PaintEventArgs e) {
        var g=e.Graphics;g.SmoothingMode=SmoothingMode.AntiAlias;
        g.ScaleTransform(Width/462f,Height/188f);
        float t=Math.Min(1,clock.ElapsedMilliseconds/1500f);
        g.TranslateTransform(0,13*(1-t)*(1-t));
        using(var shade=new SolidBrush(Color.FromArgb(9,0,0,0)))
            for(int i=1;i<=16;i++)g.FillEllipse(shade,110-i*2,143-i,242+i*4,20+i*2);
        using(var metal=new LinearGradientBrush(new Rectangle(93,39,277,113),Color.FromArgb(157,165,177),Color.FromArgb(48,52,60),72f)){
            g.FillPolygon(metal,new[]{new Point(95,83),new Point(125,43),new Point(336,43),new Point(367,83)});
            g.FillRounded(metal,93,76,276,83,15);
            using(var dark=new SolidBrush(Color.FromArgb(33,35,40)))g.FillRounded(dark,95,78,272,78,14);
            g.FillRounded(Brushes.Black,107,87,137,60,9);
            using(var pen=new Pen(Color.FromArgb((int)(255*t),234,243,255),1.6f))
                g.DrawPolygon(pen,new[]{new Point(175,94),new Point(193,100),new Point(192,121),new Point(187,130),new Point(175,138),new Point(163,130),new Point(158,121),new Point(157,100)});
            using(var font=new Font("Segoe UI",10,FontStyle.Bold))
            using(var glow=new SolidBrush(Color.FromArgb((int)(255*t),255,255,255)))g.DrawString("TID",font,glow,161,106);
            for(int i=0;i<4;i++)for(int j=0;j<7;j++)g.FillEllipse(Brushes.Black,255+i*6,97+j*6,3,3);
            g.FillEllipse(Brushes.Black,286,86,67,65);
            g.FillEllipse(metal,288,83,63,63);
            using(var dark=new SolidBrush(Color.FromArgb(40,43,50)))g.FillEllipse(dark,292,87,55,55);
            g.TranslateTransform(319,115);g.RotateTransform(-35+72*(1-(1-t)*(1-t)));
            using(var line=new Pen(Color.FromArgb(195,225,255),3))g.DrawLine(line,0,-23,0,-15);
        }
    }
}
static class Drawing {
    public static void FillRounded(this Graphics g,Brush b,int x,int y,int w,int h,int r) {
        using(var p=new GraphicsPath()){
            p.AddArc(x,y,r,r,180,90);p.AddArc(x+w-r,y,r,r,270,90);
            p.AddArc(x+w-r,y+h-r,r,r,0,90);p.AddArc(x,y+h-r,r,r,90,90);p.CloseFigure();g.FillPath(b,p);
        }
    }
}
