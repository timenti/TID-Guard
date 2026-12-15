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
[assembly: AssemblyVersion("0.5.8.0")]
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
        public bool wait,expired;
        public long approval_until,server_time;
    }
    #pragma warning restore 0649
    static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"TID Guard","Remote");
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
    readonly Label state=new DriveLabel {Left=24,Top=286,Width=414,Height=78,TextAlign=ContentAlignment.TopCenter,ForeColor=Color.FromArgb(188,196,208)};
    readonly Label title=new DriveLabel {Left=12,Top=239,Width=438,Height=46,TextAlign=ContentAlignment.MiddleCenter,Font=new Font("Segoe UI Semibold",18)};
    readonly TextBox invite=new TextBox {Left=42,Top=376,Width=218,MaxLength=4096,UseSystemPasswordChar=true,BorderStyle=BorderStyle.None,ForeColor=Color.White,BackColor=Color.FromArgb(30,33,39)};
    readonly Button connect=new ActionKey(30,424,402,true);
    readonly Button remove=new ActionKey(30,364,402,false){Text="Забыть устройство"};
    readonly Button paste=new ActionKey(288,362,144,false){Text="Вставить код"};
    readonly Panel field=new CodeField {Left=30,Top=362,Width=247,Height=48,BackColor=Ink};
    CancellationTokenSource active;
    Process worker;
    bool installing,installApproved;
    readonly DeviceArt art=new DeviceArt();
    readonly Button closeButton=new CloseKey();
    readonly LinkLabel terms=new LinkLabel{Top=363,Left=30,Width=402,Height=35,Text="Условия использования WinFsp",LinkColor=Color.LightSteelBlue,TextAlign=ContentAlignment.MiddleCenter,Visible=false};
    TaskCompletionSource<bool> driverConsent;
    static readonly Color Ink=Color.FromArgb(14,15,18);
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
        using(var line=new Pen(Color.FromArgb(54,58,66)))e.Graphics.DrawRectangle(line,0,0,ClientSize.Width-1,ClientSize.Height-1);
    }
    void Step(int percent,string stage){
        title.Text=stage;
        art.Progress(percent);
    }
    public TIDDrive() : this(Installer) {}
    internal TIDDrive(bool setup) {
        Text="TID Drive";
        Font=new Font("Segoe UI",10.5f);
        BackColor=Color.FromArgb(14,15,18);
        ForeColor=Color.White;
        AutoScaleDimensions=new SizeF(96,96);
        AutoScaleMode=AutoScaleMode.Dpi;
        ClientSize=new Size(462,502);
        StartPosition=FormStartPosition.CenterScreen;
        FormBorderStyle=FormBorderStyle.None;
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        DoubleBuffered=true;
        MouseDown+=Drag;art.MouseDown+=Drag;title.MouseDown+=Drag;
        closeButton.Click+=delegate {Close();};
        terms.LinkClicked+=delegate {Process.Start("https://github.com/winfsp/winfsp/blob/v2.2/License.txt");};
        MaximizeBox=false;
        Controls.AddRange(new Control[]{closeButton,art,title,state,connect,terms});
        closeButton.BringToFront();
        connect.Click+=async delegate {
            if(driverConsent!=null){var accepted=driverConsent;accepted.TrySetResult(true);return;}
            if(newCode){ResetUI();paste.PerformClick();return;}
            if(setup&&!installApproved)await Install();else await Toggle();
        };
        FormClosing+=delegate(object sender,FormClosingEventArgs e){
            if(installing && e.CloseReason==CloseReason.UserClosing){
                e.Cancel=true;
                if(driverConsent!=null)driverConsent.TrySetResult(false);
                else state.Text="Дождитесь завершения установки.";
            }
        };
        if(setup){
            bool installed=File.Exists(Target);
            title.Text=installed?"Обновить TID Drive":"TID Drive";
            state.Text="Файлы NanoKVM в Проводнике Windows.\nДоступ к дискам выбирается в Storage.";
            connect.Text=installed?"Обновить":"Установить";
            connect.Top=380;
            ClientSize=new Size(462,458);
            return;
        }
        Ready();
    }
    void Ready(){
        installApproved=true;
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

        remove.Click+=delegate {
            if (MessageBox.Show("Удалить локальную привязку? Отзовите доступ также на KVM.",Text,MessageBoxButtons.YesNo)!=DialogResult.Yes) return;
            try {
                var p=LoadProfile();
                if (CngKey.Exists("TID-"+p.id,Platform)) using (var key=CngKey.Open("TID-"+p.id,Platform)) key.Delete();
                File.Delete(FileName);
                ResetUI();
            } catch {
                state.Text="Не удалось удалить локальную привязку.";
                if(File.Exists(FileName)&&MessageBox.Show("Убрать повреждённый профиль в резервную копию? Проверьте прежнюю привязку в «Моих устройствах».",Text,MessageBoxButtons.YesNo)==DialogResult.Yes){
                    try{File.Move(FileName,FileName+"."+RandomId()+".bak");ResetUI();}catch{state.Text="Не удалось сохранить копию профиля.";}
                }
            }
        };
        SystemEvents.SessionSwitch+=OnSwitch;
        FormClosing+=delegate {Stop();SystemEvents.SessionSwitch-=OnSwitch;};
        ResetUI();
        Shown+=async delegate {
            if (File.Exists(FileName)) try {if (LoadProfile().mode=="auto") await Toggle();} catch {state.Text="Не удалось прочитать профиль Windows.\nВыберите «Забыть устройство» для новой привязки.";}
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
                {WorkingDirectory=temp,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true};
            Step(2,"Подготовка");state.Text="Проверяем компоненты TID Drive.";
            using(var child=Process.Start(start)) {
                string line;
                while((line=await child.StandardOutput.ReadLineAsync())!=null) {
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
                    if(line=="SHORTCUT"){Step(97,"Почти готово");state.Text="Добавляем TID Drive в меню «Пуск».";}
                }
                await Task.Run(()=>child.WaitForExit());
                if(child.ExitCode!=0||!File.Exists(Target))throw new IOException();
            }
            Step(100,"Готово");state.Text="TID Drive установлен.";
            await Task.Delay(750);
            installing=false;connect.Enabled=true;
            float factor=ClientSize.Width/462f;
            ClientSize=new Size(ClientSize.Width,(int)(502*factor));
            connect.Top=(int)(424*factor);
            Ready();
            if(Math.Abs(factor-1)>.01){
                foreach(Control item in new Control[]{invite,paste,remove,field})item.Scale(new SizeF(factor,factor));
            }
        } catch {
            terms.Visible=false;driverConsent=null;art.Idle();title.Text="Установка прервана";
            state.Text="Проверьте интернет и установку WinFsp.\nЗакройте предыдущую версию TID Drive.\nЗапустите установщик без прав администратора.";
            connect.Text="Повторить";connect.Enabled=true;
        } finally {
            installing=false;
            try {Directory.Delete(temp,true);} catch(IOException){} catch(UnauthorizedAccessException){}
        }
    }
    bool newCode;
    void ShowExpiry(bool fresh) {
        SuspendLayout();
        title.Text="Время истекло";art.Idle();art.Countdown(0);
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
        newCode=false;
        ExpiryLayout(0);
        state.Visible=true;
        state.Height=(int)Math.Round(ClientSize.Height*78.0/502);
        connect.Top=(int)Math.Round(ClientSize.Height*424.0/502);
        art.Idle();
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
                title.Text="Подтвердите доступ";art.Match(reply.code.Substring(0,3)+" "+reply.code.Substring(3));
                state.Text="Сверьте цифры на экране KVM в «Устройствах».\nПодтвердите подключение свайпом.";
                art.Countdown(reply.approval_until-reply.server_time);
                invite.Visible=false;
            } catch { key.Delete(); throw; }
        }
        return p;
    }
    static async void DiscardAttempt(Profile p,string mount) {
        try{await Request(p,"close",mount);}catch{}
        try{using(var key=CngKey.Open("TID-"+p.id,Platform))key.Delete();}catch(CryptographicException){}
    }
    static async void CloseMount(Profile p,string mount) {
        try {await Request(p,"close",mount);} catch (Exception) { /* leases expire independently */ }
    }
    async Task Toggle() {
        if (active!=null) {Stop();return;}
        if(art.Expired){ResetUI();if(!File.Exists(FileName))return;}
        if(!File.Exists(FileName)&&String.IsNullOrWhiteSpace(invite.Text)){state.Text="Сначала вставьте код из Storage.";return;}
        field.Visible=paste.Visible=invite.Visible=remove.Visible=false;
        art.Idle();active=new CancellationTokenSource();
        var token=active.Token;
        remove.Enabled=false;
        connect.Text="Отменить";
        string mount=RandomId(),message="Диск отключён.";
        Profile p=null;bool fresh=!File.Exists(FileName),paired=false;
        try {
            state.Text="Связываемся с Guard…";
            p=fresh?await Pair(mount):LoadProfile();
            token.ThrowIfCancellationRequested();
            var info=await Request(p,"status",mount);
            if (info.mode!=p.mode) {p.mode=info.mode;if(!fresh)Save(p);}
            if (p.mode=="hello") {
                var verifier=UserConsentVerifier.RequestVerificationAsync("Открыть TID Drive");
                while (verifier.Status==Windows.Foundation.AsyncStatus.Started) await Task.Delay(150,token);
                if (verifier.Status!=Windows.Foundation.AsyncStatus.Completed || verifier.GetResults()!=UserConsentVerificationResult.Verified)
                    throw new InvalidOperationException("Windows Hello не подтвердил вход.");
            }
            var deadline=DateTime.UtcNow.AddSeconds(60);
            while (true) {
                token.ThrowIfCancellationRequested();
                var result=await Request(p,"open",mount);
                if(result.expired)throw new TimeoutException();
                if (!result.wait) break;
                if(result.approval_until>0){
                    long left=Math.Max(0,Math.Min(60,result.approval_until-result.server_time));
                    deadline=DateTime.UtcNow.AddSeconds(left);art.Countdown(left);
                }
                if (!fresh) state.Text="Подтвердите доступ на KVM в разделе «Устройства».";
                if (DateTime.UtcNow>=deadline) throw new TimeoutException();
                await Task.Delay(1200,token);
            }
            token.ThrowIfCancellationRequested();
            if(fresh){Save(p);paired=true;}
            art.Idle();title.Text="TID Drive";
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
          catch (TimeoutException) { message="Время подтверждения истекло. Повторите запрос."; }
          catch (InvalidOperationException e) { message=art.Expired?"Время подтверждения истекло. Повторите запрос.":e.Message; }
          catch (Exception) { message="Не удалось подключиться. Проверьте адрес, сеть и права."; }
        finally {
            Stop();
            if (worker!=null) {worker.Dispose();worker=null;}
            if (p!=null){
                if(fresh&&!paired)DiscardAttempt(p,mount);
                else CloseMount(p,mount);
            }
            active.Dispose();
            active=null;
            if(!IsDisposed){
                if(message.StartsWith("Время подтверждения"))ShowExpiry(fresh&&!paired);
                else {ResetUI();state.Text=message;}
            }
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
            if (!first) { MessageBox.Show("TID Drive уже запущен.","TID Drive");return 1;}
            Application.EnableVisualStyles();
            Application.Run(new TIDDrive());
        }
        return 0;
    }
}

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
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        using(var format=new StringFormat{Alignment=StringAlignment.Center,LineAlignment=StringAlignment.Center})
            g.DrawString(Text,Font,primary?Brushes.Black:Brushes.White,ClientRectangle,format);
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
    public void Idle(){digits="";end=-1;progress=-1;shown=0;pulse.Stop();Invalidate();}
    public void Progress(int value){end=-1;progress=value;pulse.Start();Invalidate();}
    public void Countdown(long seconds){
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
        var ink=Color.FromArgb(14,15,18);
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
        using(var face=new Font("Segoe UI Semibold",timer?25:progress>=0?27:30,GraphicsUnit.Pixel))
        using(var small=new Font("Segoe UI Semibold",9,GraphicsUnit.Pixel))
        using(var align=new StringFormat{Alignment=StringAlignment.Center,LineAlignment=StringAlignment.Center}){
            g.DrawString(label,face,Brushes.White,161,timer?(n==0?100:92):94,align);
            using(var seconds=new Font("Segoe UI Semibold",12,GraphicsUnit.Pixel))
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
