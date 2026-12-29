// TID Host — one visible setup window, no second tray client.
using System;
using System.IO;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

using System.Collections.Generic;
using System.Linq;
using System.Web.Script.Serialization;

sealed class HostItem {
    public string id="",name="",detail="";
    public bool selected=false,locked=false,hdmi=false;
}
sealed class HostList {
    public HostItem[] rows=new HostItem[0];
    public string stamp="";
    public bool paired=false;
}
sealed class ResourceKey : CheckBox {
    public readonly HostItem Row;
    public ResourceKey(HostItem row){
        Row=row;Checked=row.selected;AutoCheck=!row.locked;
        AccessibleName=row.name+" "+row.detail;Text=AccessibleName;
        Cursor=row.locked?Cursors.Default:Cursors.Hand;TabStop=!row.locked;
        SetStyle(ControlStyles.UserPaint|ControlStyles.AllPaintingInWmPaint|ControlStyles.OptimizedDoubleBuffer,true);
        AutoSize=false;
    }
    protected override void OnPaint(PaintEventArgs e){
        var g=e.Graphics;float f=Height/56f,w=Width/f;
        g.Clear(Color.Black);g.ScaleTransform(f,f);g.SmoothingMode=SmoothingMode.AntiAlias;
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        bool hover=!Row.locked&&ClientRectangle.Contains(PointToClient(MousePosition));
        using(var path=new GraphicsPath()){
            path.AddArc(1,1,24,24,180,90);path.AddArc(w-25,1,24,24,270,90);
            path.AddArc(w-25,31,24,24,0,90);path.AddArc(1,31,24,24,90,90);path.CloseFigure();
            using(var bg=new SolidBrush(hover?Color.FromArgb(36,37,42):Color.FromArgb(21,22,25)))g.FillPath(bg,path);
            if(Focused&&ShowFocusCues)g.DrawPath(Pens.White,path);
        }
        using(var p=new Pen(Color.FromArgb(209,215,223),1.6f)){
            p.LineJoin=LineJoin.Round;
            if(Row.id.StartsWith("m")){
                g.DrawRectangle(p,16,17,23,15);g.DrawLine(p,27,32,27,37);g.DrawLine(p,21,37,33,37);
            }else{
                g.DrawPolygon(p,new Point[]{new Point(15,29),new Point(20,18),new Point(35,18),new Point(40,29),new Point(40,37),new Point(15,37)});
                g.DrawLine(p,15,29,40,29);g.FillEllipse(Brushes.White,33,32,3,3);
            }
        }
        using(var primary=new Font("Segoe UI Semibold",15,GraphicsUnit.Pixel))
        using(var small=new Font("Segoe UI",12,GraphicsUnit.Pixel))
        using(var muted=new SolidBrush(Color.FromArgb(167,173,184)))
        using(var fmt=new StringFormat{Trimming=StringTrimming.EllipsisCharacter,FormatFlags=StringFormatFlags.NoWrap}){
            g.DrawString(Row.name,primary,Brushes.White,new RectangleF(52,8,w-129,22),fmt);
            g.DrawString(Row.hdmi&&!Row.locked&&!Checked?"Дублировать выбранный монитор":Row.detail,small,muted,new RectangleF(52,29,w-129,20),fmt);
            if(Row.locked){g.DrawString("HDMI",small,muted,w-52,19);return;}
        }
        float x=w-57;
        using(var track=new GraphicsPath()){
            track.AddArc(x,17,22,22,90,180);track.AddArc(x+19,17,22,22,270,180);track.CloseFigure();
            g.FillPath(Checked?Brushes.White:Brushes.DimGray,track);
        }
        g.FillEllipse(Checked?Brushes.Black:Brushes.White,x+(Checked?22:3),20,16,16);
    }
}

sealed class TIDHost : Form {
    readonly DeviceArt art=new DeviceArt();
    readonly Button close=new CloseKey();
    readonly DriveLabel title=Caption(239,42,18,true);
    readonly DriveLabel hint=Caption(285,55,10.5f,false);
    readonly ActionKey main=new ActionKey(30,356,402,true);
    readonly ActionKey check=new ActionKey(30,414,196,false){Text="Проверить связь"};
    readonly ActionKey full=new ActionKey(236,414,196,false){Text="Мониторы и диски"};
    readonly System.Windows.Forms.Timer tick=new System.Windows.Forms.Timer{Interval=250};
    bool busy,waiting,advanced,canRetry;
    string letter="",retry="Connect";
    volatile string activeDirectory;

    static DriveLabel Caption(int y,int h,float size,bool bold) {
        return new DriveLabel{Left=22,Top=y,Width=418,Height=h,AutoSize=false,
            Font=new Font(bold?"Segoe UI Semibold":"Segoe UI",size),
            ForeColor=bold?Color.White:Color.FromArgb(176,178,185),TextAlign=ContentAlignment.MiddleCenter};
    }
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool ReleaseCapture();
    [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr w,int msg,IntPtr wp,IntPtr lp);
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd,int attr,ref int value,int size);
    float scale=1;
    bool nativeRound;
    protected override void OnHandleCreated(EventArgs e){
        base.OnHandleCreated(e);int round=2;
        try{nativeRound=DwmSetWindowAttribute(Handle,33,ref round,4)==0;}catch{}
        RoundCorners();
    }
    void RoundCorners(){
        if(nativeRound||ClientSize.Width<40)return;
        int w=ClientSize.Width,h=ClientSize.Height,d=(int)(32*scale);
        using(var path=new GraphicsPath()){
            path.AddArc(0,0,d,d,180,90);path.AddArc(w-d,0,d,d,270,90);
            path.AddArc(w-d,h-d,d,d,0,90);path.AddArc(0,h-d,d,d,90,90);path.CloseFigure();
            Region=new Region(path);
        }
    }
    void ResizeDpi(int dpi){
        float next=Math.Max(1f,dpi/96f);
        if(Math.Abs(next-scale)<.001f)return;
        var factor=new SizeF(next/scale,next/scale);
        SuspendLayout();
        foreach(Control item in Controls)item.Scale(factor);
        int height=(int)Math.Round(ClientSize.Height*next/scale);
        scale=next;ClientSize=new Size((int)(462*scale),height);
        RoundCorners();ResumeLayout(true);if(advanced)LayoutChoices();Invalidate(true);
    }
    protected override void WndProc(ref Message m){
        if(m.Msg==0x02E0&&IsHandleCreated){
            ResizeDpi((int)m.WParam&65535);
            Location=new Point(Marshal.ReadInt32(m.LParam),Marshal.ReadInt32(m.LParam,4));return;
        }
        base.WndProc(ref m);
    }
    protected override void OnPaint(PaintEventArgs e){
        base.OnPaint(e);
        var g=e.Graphics;g.ScaleTransform(scale,scale);g.SmoothingMode=SmoothingMode.AntiAlias;
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        using(var pen=new Pen(Color.FromArgb(49,50,53),1))g.DrawLine(pen,31,53,431,53);
        var prev=g.Save();g.TranslateTransform(31,20);g.ScaleTransform(.41f,.41f);
        using(var p=new GraphicsPath()){
            p.AddPolygon(new Point[]{new Point(3,0),new Point(41,0),new Point(38,8),new Point(25,8),new Point(25,36),new Point(15,36),new Point(15,8),new Point(0,8)});
            p.AddRectangle(new Rectangle(44,0,10,36));
            p.StartFigure();p.AddLine(61,0,79,0);p.AddBezier(79,0,107,0,107,36,79,36);
            p.AddLines(new Point[]{new Point(79,36),new Point(61,36),new Point(61,14),new Point(71,14),new Point(71,28),new Point(79,28)});
            p.AddBezier(79,28,93,28,93,8,79,8);p.AddLine(79,8,58,8);p.CloseFigure();
            g.FillPath(Brushes.White,p);
        }
        g.Restore(prev);
        using(var f=new Font("Segoe UI",17,GraphicsUnit.Pixel))g.DrawString("Host",f,Brushes.White,76,15);
    }
    public TIDHost(){
        Text="TID Host";Icon=Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
        FormBorderStyle=FormBorderStyle.None;AutoScaleMode=AutoScaleMode.None;
        BackColor=Color.Black;ForeColor=Color.White;StartPosition=FormStartPosition.CenterScreen;
        ClientSize=new Size(462,492);DoubleBuffered=true;KeyPreview=true;
        art.Top=53;
        Controls.AddRange(new Control[]{main,check,full,close,art,title,hint,resources});
        MouseDown+=delegate(object s,MouseEventArgs e){
            if(e.Button==MouseButtons.Left){ReleaseCapture();SendMessage(Handle,0xA1,(IntPtr)2,IntPtr.Zero);}
        };
        close.Click+=delegate{if(waiting)CancelPairing();else Close();};
        FormClosing+=delegate(object s,FormClosingEventArgs e){if(busy&&e.CloseReason==CloseReason.UserClosing)e.Cancel=true;};
        FormClosed+=delegate{tick.Dispose();};
        KeyDown+=delegate(object s,KeyEventArgs e){if(e.KeyCode==Keys.Escape&&!busy){if(advanced)Home();else Close();}};
        main.Click+=delegate{if(waiting)CancelPairing();else Primary();};
        check.Click+=delegate{if(advanced)Home();else Run("Check");};
        full.Click+=delegate{Run("Inventory");};
        art.Action=delegate(string msg){
            if(busy||advanced)return;
            if(msg=="run0")check.PerformClick();
            if(msg=="run1")main.PerformClick();
            if(msg=="select0"||msg=="select1"){
                check.Selected=msg=="select0";main.Selected=!check.Selected;
                check.Invalidate();main.Invalidate();
            }
        };
        tick.Tick+=delegate{if(waiting&&art.Expired){tick.Stop();Set("Время истекло","");}};
        Load+=delegate{try{ResizeDpi((int)GetDpiForWindow(Handle));}catch(EntryPointNotFoundException){}CenterToScreen();};
        Shown+=delegate{art.LiveModel();Run("Check");};
        Home();
    }
    void CancelPairing(){
        string dir=activeDirectory;
        if(dir==null)return;
        try{File.WriteAllText(Path.Combine(dir,"cancel.request"),"");main.Enabled=false;}catch(IOException){}
    }
    readonly Panel resources=new Panel{AutoScroll=true,Visible=false,BackColor=Color.Black};
    HostList inventory;
    string selection;
    void LayoutChoices(){
        float z=scale;
        int maximum=Math.Max(395,Math.Min(640,(int)(Screen.FromControl(this).WorkingArea.Height/z)-16));
        int content=resources.AutoScrollMinSize.Height;
        int height=Math.Min(maximum,Math.Max(460,(int)(content/z)+234));
        Fit(height);
        title.SetBounds((int)(20*z),(int)(64*z),(int)(422*z),(int)(39*z));
        hint.SetBounds((int)(12*z),(int)(101*z),(int)(438*z),(int)(39*z));
        resources.SetBounds((int)(30*z),(int)(146*z),(int)(402*z),(int)((height-232)*z));
        int rw=resources.Width-(content>resources.Height?SystemInformation.VerticalScrollBarWidth+2:0);
        foreach(Control item in resources.Controls)item.Width=rw;
        main.SetBounds((int)(166*z),(int)((height-69)*z),(int)(266*z),(int)(48*z));
        check.SetBounds((int)(30*z),main.Top,(int)(126*z),main.Height);
        var area=Screen.FromControl(this).WorkingArea;
        if(Bottom>area.Bottom)Top=Math.Max(area.Top,area.Bottom-Height-6);
    }
    void ShowChoices(HostList list){
        advanced=true;inventory=list;art.Visible=full.Visible=false;
        title.Visible=hint.Visible=check.Visible=main.Visible=true;
        Set("Мониторы и диски",list.paired?"Выбери, что будет доступно через KVM":"При первом подключении сверь код на KVM");
        main.Text=list.paired?"Применить":"Подключить к KVM";main.Enabled=true;check.Text="Назад";
        resources.Visible=false;
        while(resources.Controls.Count>0)resources.Controls[0].Dispose();
        int y=0;
        foreach(string group in new[]{"m","d"}){
            Label label=new Label{Text=group=="m"?"Мониторы":"Диски  ·  чтение и запись",Font=new Font("Segoe UI Semibold",10),
                TextAlign=ContentAlignment.MiddleLeft,ForeColor=Color.FromArgb(195,200,209)};
            label.SetBounds(0,(int)(y*scale),398,(int)(32*scale));resources.Controls.Add(label);y+=32;
            var items=list.rows.Where(r=>r.id.StartsWith(group)).ToArray();
            foreach(HostItem row in items){
                var button=new ResourceKey(row);
                button.CheckedChanged+=delegate{UpdateDisplayChoice();};
                button.SetBounds(0,(int)(y*scale),398,(int)(56*scale));
                resources.Controls.Add(button);y+=60;
            }
            if(items.Length==0){
                var empty=new Label{Text=group=="m"?"Нет активных экранов":"Нет доступных дисков",TextAlign=ContentAlignment.MiddleLeft,ForeColor=Color.DarkGray};
                empty.SetBounds(0,(int)(y*scale),398,(int)(35*scale));resources.Controls.Add(empty);y+=38;
            }
            y+=5;
        }
        resources.AutoScrollMinSize=new Size(0,(int)(y*scale));LayoutChoices();resources.Visible=true;
        resources.AutoScrollPosition=Point.Empty;resources.BringToFront();
        UpdateDisplayChoice();
        resources.Focus();
    }
    void UpdateDisplayChoice(){
        var screens=resources.Controls.OfType<ResourceKey>().Where(c=>c.Row.id.StartsWith("m")).ToArray();
        bool mirror=screens.Any(c=>c.Row.hdmi&&!c.Checked);
        main.Enabled=!mirror||screens.Any(c=>!c.Row.hdmi&&c.Checked);
        hint.Text=!main.Enabled?"Выбери монитор для дублирования":mirror?"В удалённом меню останутся только мониторы ПК":
            inventory.paired?"Выбери, что будет доступно через KVM":"При первом подключении сверь код на KVM";
    }
    void ApplyChoices(){
        if(inventory==null||!main.Enabled)return;
        var ids=resources.Controls.OfType<ResourceKey>().Where(c=>c.Checked&&!c.Row.locked).Select(c=>c.Row.id).ToArray();
        selection=new JavaScriptSerializer().Serialize(new{stamp=inventory.stamp,ids=ids});
        Run("Apply");
    }

    void Fit(int height){
        int next=(int)(height*scale);
        if(ClientSize.Height==next)return;
        ClientSize=new Size(ClientSize.Width,next);RoundCorners();
    }
    void Set(string head,string sub){title.Text=head;hint.Text=sub;}
    void Home(){
        advanced=false;canRetry=false;letter="";resources.Visible=false;art.Visible=hint.Visible=true;
        title.SetBounds((int)(22*scale),(int)(239*scale),(int)(418*scale),(int)(42*scale));
        hint.SetBounds((int)(22*scale),(int)(285*scale),(int)(418*scale),(int)(55*scale));
        main.SetBounds((int)(30*scale),(int)(356*scale),(int)(402*scale),(int)(48*scale));
        check.SetBounds((int)(30*scale),(int)(414*scale),(int)(196*scale),(int)(48*scale));
        main.Enabled=true;
        if(!busy){Fit(492);check.Visible=true;full.Left=(int)(236*scale);full.Width=(int)(196*scale);main.Top=(int)(356*scale);}
        art.Idle();art.Sync(true,1,false,false,"");
        check.Text="Проверить связь";check.Width=(int)(196*scale);full.Visible=true;
        main.Text="Подключить диск";main.Selected=check.Selected=false;
        Set("Диск KVM по USB","Встроенная память и SD-карта появятся\nв Проводнике на этом компьютере.");
    }
    void Primary(){
        if(busy)return;
        if(advanced){ApplyChoices();return;}
        if(letter!=""){Run("Open");return;}
        Run(canRetry?retry:"Connect");
    }
    void ShowState(string msg){
        if(!Regex.IsMatch(msg,@"^(NEW|KNOWN|PAIR|INSTALL|AGENT|LINK|DISPLAY|VERIFY|READY [A-Z]:|CODE [0-9]{6}|ERROR [A-Z0-9]+)$"))return;
        waiting=msg.StartsWith("CODE ");
        if(busy){
            main.Visible=waiting;main.Enabled=true;close.Visible=waiting;close.Enabled=waiting;
            Fit(waiting?430:366);
        }
        if(waiting){
            main.Text="Отменить";
            art.Idle();art.Match(msg.Substring(5));art.Countdown(60);tick.Start();
            Set("Сверьте код","Если цифры совпадают, подтвердите\nподключение на экране KVM.");return;
        }
        tick.Stop();
        if(msg=="PAIR"){art.Progress(18);Set("Запрос на KVM","Готовим код для сверки.");return;}
        if(msg=="INSTALL"){art.Progress(62);Set("Настройка Windows","Если Windows запросит разрешение,\nпроверьте издателя и подтвердите установку.");return;}
        if(msg=="AGENT"){art.Progress(71);Set("Обновление мониторов","Запускаем агент в Windows.");return;}
        if(msg=="LINK"){art.Progress(82);Set("Проверка подключения","Проверяем мониторы и диски.");return;}
        if(msg=="DISPLAY"){art.Progress(93);Set("Проверка экрана","Проверяем расположение экранов.");return;}
        if(msg=="VERIFY"){art.Progress(90);Set("Проверка диска","Проверяем, что содержимое диска доступно.");return;}
        art.Idle();
        if(msg=="NEW"||msg=="KNOWN"||msg=="ERROR CANCELLED"){
            Home();
            if(msg=="KNOWN"){main.Text="Восстановить диск";Set("ПК уже знаком с KVM","Проверим сохранённое подключение\nи восстановим диск в Проводнике.");}
            return;
        }
        if(msg.StartsWith("READY ")){
            letter=msg.Substring(6);main.Text="Открыть "+letter;
            Set("Диск подключён","После входа в Windows диск "+letter+" будет\nподключаться по USB автоматически.");
            art.Sync(true,0,true,false,"ok");return;
        }
        string err=msg.Substring(6);
        canRetry=true;main.Text="Повторить";
        art.Sync(true,0,false,false,"error");
        switch(err){
            case "USB": Set("Подключите KVM","Подключите USB-кабель с передачей данных\nи включите USB-сеть на KVM.");retry="Check";main.Text="Проверить USB";check.Visible=false;full.Width=(int)(402*scale);full.Left=(int)(30*scale);break;
            case "USER": Set("Запустите обычным способом","Откройте TID Host без прав администратора.");break;
            case "EXPIRED": Set("Время истекло","");hint.Visible=false;main.Text="Запросить снова";main.Top=(int)(300*scale);check.Visible=full.Visible=false;Fit(376);break;
            case "PROFILE": Set("Проверьте устройство","Профиль не подходит к этому подключению.\nПрежние настройки сохранены.");break;
            case "STALE": Set("Список изменился","Проверьте выбор ещё раз.");break;
            case "INVENTORY": Set("Не удалось прочитать список","Проверьте подключение мониторов и дисков.");break;
            case "MIRROR": Set("Режим экрана не изменён","Не удалось изменить расположение экранов.");break;
            case "TASKCANCEL": Set("Обновление отменено","Прежний агент продолжает работать.");break;
            case "TASKRESTORE": Set("Проверьте запуск","Не удалось вернуть задание Windows.");break;
            case "TASKCODE31": Set("Другой профиль Windows","Задание должно принадлежать текущему пользователю.");break;
            case "TASKCODE32": Set("Нет файлов агента","Проверьте установку TID Host.");break;
            case "TASKCODE33": Set("Неизвестный агент","Текущее задание оставлено без изменений.");break;
            case "TASKCODE34": case "TASKCODE35": case "TASKCODE37":
                Set("Ошибка планировщика","Код "+err.Substring(8)+". Прежний агент работает.");break;
            case "TASKUPDATE": Set("Задание не обновлено","Windows не разрешила изменить запуск агента.");break;
            case "TASKSTART": Set("Агент не ответил","Восстановлена предыдущая версия.");break;
            case "TASKSTOP": Set("Агент занят","Не удалось остановить прежнюю версию.");break;
            case "TASKCOPY": Set("Файлы агента заняты","Восстановлена предыдущая версия.");break;
            case "AGENT": Set("Ошибка обновления","Проверьте запуск агента мониторов.");break;
            case "VERSION": Set("Установлен более новый агент","Откройте свежий TID Host с KVM.");break;
            case "BINDING": Set("Проверьте привязку мониторов","Не удалось подтвердить предыдущий выбор.");break;
            case "TASKBINDING": Set("KVM не подтвердила доступ","Восстановлены прежние настройки.");break;
            case "LINK": Set("Нет ответа от ПК","Проверьте связь с мониторами и дисками.");break;
            case "APPLY": Set("Настройки не применены","Проверьте подключение KVM и повторите.");break;
            case "IDLE":case "STOP": Set("Диск занят","Завершите копирование и закройте файлы.");break;
            case "RESTORED": Set("Обновление отменено","Восстановлены прежние настройки диска.");break;
            case "ROLLBACK": Set("Нужна проверка","Не удалось восстановить профиль.\nРезервная копия сохранена.");retry="Check";break;
            case "VERIFY": Set("Диск пока недоступен","Проверьте кабель и состояние WinFsp.\nЕсли Windows просила перезагрузку, выполните её.");retry="Check";break;
            case "PAIR": Set("Нет подтверждения","Проверьте подключение к KVM и повторите запрос.");break;
            default: Set("Настройка прервана","Проверьте разрешения Windows и USB-соединение.");break;
        }
    }
    static void CopyResource(string name,string target){
        using(var input=Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        using(var file=new FileStream(target,FileMode.CreateNew,FileAccess.Write,FileShare.None))input.CopyTo(file);
    }
    static void Prepare(string dir,bool setup){
        string storage=Path.Combine(dir,"Storage");
        Directory.CreateDirectory(storage);
        foreach(string name in new[]{"server.der","usb.txt","Host-Setup.ps1"})CopyResource(name,Path.Combine(dir,name));
        foreach(string name in new[]{"PortableKVM.Common.ps1","PortableKVM.Mount.ps1","Install-PortableKVM.ps1","Start-PortableKVM.ps1","Uninstall-PortableKVM.ps1","HostBridge.cs"})
            CopyResource(name,Path.Combine(storage,name));
        if(!setup)return;
        var ips=File.ReadAllLines(Path.Combine(dir,"usb.txt"));
        foreach(string name in new[]{"Install-NanoKVM.ps1","Install-WindowsPortable.ps1","windows-monitor-agent.ps1","MonitorInventory.ps1","NanoKVM-Projector.cs","NanoKVM-DisplayTopology.ps1","Choose-HDMI.ps1","Login-HDMI.ps1","TIDMonitorHost.exe"}){
            string path=Path.Combine(dir,name);
            CopyResource(name,path);
            if(name.StartsWith("Install-")){
                string code=File.ReadAllText(path,Encoding.UTF8).Replace("__USB_WINDOWS__",ips[0]).Replace("__USB_KVM__",ips[1]);
                File.WriteAllText(path,code,new UTF8Encoding(true));
            }
        }
        var deps=Path.Combine(storage,"packages");
        Directory.CreateDirectory(deps);
        CopyResource("rclone-v1.76.0-windows-amd64.zip",Path.Combine(deps,"rclone-8b4fd2737ade4e70.zip"));
        CopyResource("winfsp-2.2.26323.msi",Path.Combine(deps,"winfsp-36ce01f9eedbbe68.msi"));
    }
    // The persistent USB controller can inherit PowerShell's pipes. EOF is
    // therefore not a completion signal for this one-shot setup process.
    static string ReadSetup(Process child,Action<string> progress){
        child.ErrorDataReceived+=delegate{};
        child.Start();child.BeginErrorReadLine();
        string result="ERROR SETUP";
        while(true){
            var read=child.StandardOutput.ReadLineAsync();
            while(!read.Wait(200)){
                if(child.HasExited && !read.Wait(1000))return "ERROR SETUP";
            }
            string line=read.Result;
            if(line==null)break;
            if(!line.StartsWith("TID ",StringComparison.Ordinal))continue;
            string value=line.Substring(4);
            if(Regex.IsMatch(value,@"^(NEW|KNOWN|READY [A-Z]:|APPLIED|ERROR [A-Z0-9]+)$")||
               (value.StartsWith("ITEMS ")&&value.Length<65536)){
                result=value;
                break;
            }
            progress(value);
        }
        // Parameterless WaitForExit also waits for inherited stderr to close.
        if(!child.WaitForExit(5000))return "ERROR SETUP";
        return child.ExitCode==0||result.StartsWith("ERROR ")?result:"ERROR SETUP";
    }
    string Worker(string command,string input){
        string dir=Path.Combine(Path.GetTempPath(),"TIDHost-"+Guid.NewGuid().ToString("N"));
        var acl=new DirectorySecurity();
        acl.SetAccessRuleProtection(true,false);
        acl.AddAccessRule(new FileSystemAccessRule(WindowsIdentity.GetCurrent().User,FileSystemRights.FullControl,
            InheritanceFlags.ContainerInherit|InheritanceFlags.ObjectInherit,PropagationFlags.None,AccessControlType.Allow));
        Directory.CreateDirectory(dir,acl);
        try{
            activeDirectory=dir;
            Prepare(dir,command!="Check");
            if(command=="Apply")File.WriteAllText(Path.Combine(dir,"selection.json"),input,Encoding.UTF8);
            var info=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -ExecutionPolicy RemoteSigned -File \""+Path.Combine(dir,"Host-Setup.ps1")+"\" -Action "+command){
                WorkingDirectory=dir,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true
            };
            using(var child=new Process{StartInfo=info}){
                string result=ReadSetup(child,value=>{
                    if(command=="Apply"&&(value=="TASK"||value=="RESTORETASK")){
                        BeginInvoke((Action)(()=>Set("Запуск мониторов","Если появится запрос Windows, подтвердите\nизменение задания TID Host.")));
                        int code=ChangeMonitorLauncher(value=="RESTORETASK");
                        child.StandardInput.WriteLine(code);
                        child.StandardInput.Flush();
                    }else if(Regex.IsMatch(value,@"^(PAIR|CODE [0-9]{6}|VERIFY|INSTALL|AGENT|LINK|DISPLAY)$")){
                        BeginInvoke((Action)(()=>ShowState(value)));
                    }
                });
                if(result.StartsWith("ITEMS ")){
                    if(command!="Inventory")return "ERROR SETUP";
                    var json=Encoding.UTF8.GetString(Convert.FromBase64String(result.Substring(6)));
                    inventory=new JavaScriptSerializer().Deserialize<HostList>(json);
                    return "ITEMS";
                }
                if(result=="APPLIED"&&command!="Apply")return "ERROR SETUP";
                return result;
            }
        }finally{
            activeDirectory=null;
            foreach(var name in new[]{"Windows-connection.json","monitor-pairing.token"}){
                try{File.Delete(Path.Combine(dir,name));}catch(IOException){}
            }
            try{Directory.Delete(dir,true);}catch(IOException){}catch(UnauthorizedAccessException){}
        }
    }
    async void Run(string mode){
        if(busy)return;
        busy=true;
        var input=selection;
        string command=mode=="Open"?"Check":mode;
        Home();retry=command;main.Top=(int)(356*scale);full.Left=(int)(236*scale);full.Width=(int)(196*scale);
        main.Visible=check.Visible=full.Visible=false;
        close.Visible=close.Enabled=false;Fit(366);
        if(command=="Inventory")Set("Мониторы и диски","Проверяем устройства этого ПК.");else if(command=="Apply")Set("Подключение","Сохраняем выбранные устройства.");else Set("Проверка подключения","Ищем KVM на USB.");
        art.Sync(true,0,false,false,"checking");
        string result;
        try{result=await Task.Run(()=>Worker(command,input));}catch{result="ERROR SETUP";}
        if(IsDisposed)return;
        if(command=="Apply")retry="Inventory";
        if(mode=="Open"&&!result.StartsWith("READY "))result="ERROR VERIFY";
        if(result.StartsWith("READY ")&&command!="Check"){
            art.Progress(100);await Task.Delay(480);
        }
        busy=false;main.Visible=main.Enabled=check.Visible=full.Visible=close.Visible=close.Enabled=true;
        Fit(492);
        if(result=="ITEMS"){ShowChoices(inventory);return;}
        if(result=="APPLIED"){Home();Set("Готово","Выбранные устройства подключены к KVM.");art.Sync(true,0,false,false,"ok");await Task.Delay(1300);if(!IsDisposed&&!busy&&!advanced)Run("Check");return;}
        ShowState(result);
        if(letter!=""&&mode!="Check"){
            await Task.Delay(650);
            if(IsDisposed||busy||advanced||letter=="")return;
            try{
                Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),letter+"\\"){UseShellExecute=false});
                Close();
            }catch{Set("Диск подключён","Откройте "+letter+" в Проводнике.");}
        }
    }
    // The only elevated operation is changing the action of the current
    // user's existing, limited interactive task. Never execute the agent here.
    static int ConfigureMonitorTask(bool restore){
        try{
            const string name="Timenti NanoKVM Monitor Capture";
            var user=WindowsIdentity.GetCurrent();
            dynamic service=Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service",true));
            service.Connect();
            dynamic folder=service.GetFolder(@"\");
            dynamic definition=folder.GetTask(name).Definition;
            dynamic principal=definition.Principal;
            string owner=principal.UserId;
            SecurityIdentifier sid=owner.StartsWith("S-1-",StringComparison.OrdinalIgnoreCase)?
                new SecurityIdentifier(owner):(SecurityIdentifier)new NTAccount(owner).Translate(typeof(SecurityIdentifier));
            if(!user.User.Equals(sid)||(int)principal.RunLevel!=0||(int)principal.LogonType!=3||
                    (int)definition.Actions.Count!=1)return 31;
            string dir=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),@"Timenti\NanoKVM\Monitors");
            string runner=Path.Combine(dir,"Start-MonitorAgent.ps1");
            string launcher=Path.Combine(dir,"TIDMonitorHost.exe");
            if(!File.Exists(runner)||!File.Exists(launcher))return 32;
            dynamic action=definition.Actions[1];
            string current=action.Path;
            if(restore){
                if(!String.Equals(current,launcher,StringComparison.OrdinalIgnoreCase))return 33;
                action.Path=Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe");
                action.Arguments="-NoProfile -ExecutionPolicy RemoteSigned -WindowStyle Hidden -File \""+runner+"\"";
                action.WorkingDirectory=dir;
            }else{
                if(!String.Equals(Path.GetFileName(current),"powershell.exe",StringComparison.OrdinalIgnoreCase)&&
                   !String.Equals(current,Path.Combine(dir,"TIDMonitor.exe"),StringComparison.OrdinalIgnoreCase))return 33;
                action.Path=launcher;
                action.Arguments="";
                action.WorkingDirectory=dir;
            }
            // TASK_UPDATE | TASK_IGNORE_REGISTRATION_TRIGGERS, interactive token.
            folder.RegisterTaskDefinition(name,definition,36,owner,null,3,null);
            return 0;
        }catch(UnauthorizedAccessException){return 5;}
        catch(COMException error){return error.ErrorCode==unchecked((int)0x80070005)?5:34;}
        catch(Exception){return 35;}
    }
    static int ChangeMonitorLauncher(bool restore){
        int code=ConfigureMonitorTask(restore);
        if(code!=5)return code;
        try{
            var info=new ProcessStartInfo(Application.ExecutablePath,restore?"--restore-monitor-task":"--update-monitor-task"){
                UseShellExecute=true,Verb="runas",WorkingDirectory=Environment.SystemDirectory
            };
            using(var process=Process.Start(info)){
                process.WaitForExit();
                return process.ExitCode;
            }
        }catch(System.ComponentModel.Win32Exception ex){return ex.NativeErrorCode==1223?36:37;}
    }
    [STAThread] static void Main(string[] args){
        if(args.Length==1&&(args[0]=="--update-monitor-task"||args[0]=="--restore-monitor-task")){
            Environment.ExitCode=ConfigureMonitorTask(args[0]=="--restore-monitor-task");
            return;
        }
        try{SetProcessDpiAwarenessContext((IntPtr)(-4));}catch(EntryPointNotFoundException){}
        bool created;
        using(var mutex=new Mutex(true,@"Local\TIDHostSetup-"+WindowsIdentity.GetCurrent().User.Value,out created)){
            if(!created)return;
            Application.EnableVisualStyles();Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new TIDHost());
        }
    }
}
