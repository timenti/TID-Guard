# Portable KVM Windows connector. Windows PowerShell 5.1 / .NET Framework 4.8.
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

# Windows may still report a mounted drive after the backend rejects reads.
# Allow at most one outstanding directory read, even after a timeout.
function Get-KvmRootStatus([hashtable]$Probe, [string]$Path, [int]$WorkerId) {
    if ($Probe['reader']) {
        if (!$Probe.pending.IsCompleted) {
            if ($Probe.worker -ne $WorkerId -or $Probe.path -ne $Path) { return 'checking' }
            if ($Probe.clock.ElapsedMilliseconds -ge 12000) { return 'timeout' }
            return $Probe.status
        }
        try {
            $result = $Probe.reader.EndInvoke($Probe.pending)
            $ok = $result.Count -eq 1 -and $result[0] -eq $true -and !$Probe.reader.HadErrors
        } catch { $ok = $false } finally {
            $Probe.reader.Dispose()
            $Probe.reader = $null
            $Probe.pending = $null
        }
        $Probe.status = if ($ok) { 'mounted' } else { 'unavailable' }
        $Probe.clock.Restart()
    }
    if ($Probe['worker'] -ne $WorkerId -or $Probe['path'] -ne $Path) {
        $Probe.Clear()
        $Probe.status = 'checking'
        $Probe.worker = $WorkerId
        $Probe.path = $Path
    } elseif ($Probe['clock']) {
        $delay = if ($Probe.status -eq 'mounted') { 30000 } else { 6000 }
        if ($Probe.clock.ElapsedMilliseconds -lt $delay) { return $Probe.status }
    }
    try {
        $Probe.clock = [Diagnostics.Stopwatch]::StartNew()
        $Probe.reader = [PowerShell]::Create()
        $null = $Probe.reader.AddScript({
            param($root)
            $ErrorActionPreference = 'Stop'
            $items = [IO.Directory]::EnumerateFileSystemEntries($root).GetEnumerator()
            try { $null = $items.MoveNext() } finally { $items.Dispose() }
            return $true
        }).AddArgument($Path)
        $Probe.pending = $Probe.reader.BeginInvoke()
    } catch {
        if ($Probe['reader']) { $Probe.reader.Dispose() }
        $Probe.reader = $null
        $Probe.clock.Restart()
        $Probe.status = 'unavailable'
    }
    return $Probe.status
}

function Get-KvmUsbLink($Device) {
    $hostConfig = Get-KvmProperty $Device 'host'
    if ($hostConfig) { return $hostConfig }
    return Get-KvmProperty (Get-KvmProperty $Device 'usb_drive') 'link'
}

function Get-KvmUsbEndpoint($Device) {
    $hostConfig = Get-KvmUsbLink $Device
    $ip = [Net.IPAddress]::Parse([string]$hostConfig.usb_kvm_ipv4)
    if ($ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
        $ip.ToString() -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)') { throw 'Invalid USB endpoint.' }
    return ('https://' + $ip.ToString() + ':28503')
}

function Connect-KvmUsbDrive($Device, [scriptblock]$ShowCode=$null, [switch]$HostOnly) {
    $link = Get-KvmUsbLink $Device
    if (!(Get-KvmUsbAdapter $link)) { throw 'Connect the KVM USB cable first.' }
    $endpoint = Get-KvmUsbEndpoint $Device
    $certificate = [Convert]::FromBase64String([string]$Device.usb_drive.certificate)
    $expected = [Security.Cryptography.X509Certificates.X509Certificate2]::new($certificate)
    $region = [string]$Device.usb_drive.region
    if ($region -notmatch '^[a-z0-9-]{1,48}$') { throw 'Invalid USB region.' }
    if (!('PortableKvmUsb' -as [type])) {
        Add-Type -ReferencedAssemblies System.Windows.Forms,System.Drawing,System -TypeDefinition @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Windows.Forms;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

// One logical canvas on each monitor. Text, the mark and the timer are redrawn at native DPI.
public sealed class TidUsbPrompt : Form {
    const int W=448,H=320;
    readonly string pc, digits;
    readonly Stopwatch clock;
    readonly float scale;
    bool hover;
    public bool Expired,Retry,HostOnly;
    [DllImport("shcore.dll")] static extern int GetDpiForMonitor(IntPtr m,int type,out uint x,out uint y);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(Point pt,uint fallback);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr dpi);
    public static IntPtr DpiContext(IntPtr value) {
        try{return SetThreadDpiAwarenessContext(value);}catch(EntryPointNotFoundException){return IntPtr.Zero;}
    }
    public TidUsbPrompt(Screen screen,string computer,string code,Stopwatch time) {
        clock=time;pc=computer;digits=code;
        Text="TID Guard"; AutoScaleMode=AutoScaleMode.None;
        FormBorderStyle=FormBorderStyle.None; StartPosition=FormStartPosition.Manual;
        TopMost=true; ShowInTaskbar=screen.Primary; BackColor=Color.Black;
        DoubleBuffered=true; KeyPreview=true;
        var area=screen.WorkingArea;
        float dpi=1;
        try {
            uint x,y;
            if(GetDpiForMonitor(MonitorFromPoint(new Point(area.Left+5,area.Top+5),2),0,out x,out y)==0)
                dpi=x/96f;
        }catch(ExternalException){}catch(DllNotFoundException){}catch(EntryPointNotFoundException){}
        scale=Math.Min(dpi,Math.Min((area.Width-16)/(float)W,(area.Height-16)/(float)H));
        ClientSize=new Size((int)Math.Round(W*scale),(int)Math.Round(H*scale));
        Location=new Point(area.Left+(area.Width-Width)/2,area.Top+(area.Height-Height)/2);
        using(var path=Round(0,0,Width,Height,24*scale))Region=new Region(path);
        AccessibleName="TID Guard. Диск по USB. "+pc;
    }
    static GraphicsPath Round(float x,float y,float w,float h,float r) {
        float d=r*2;var p=new GraphicsPath();
        p.AddArc(x,y,d,d,180,90);p.AddArc(x+w-d,y,d,d,270,90);
        p.AddArc(x+w-d,y+h-d,d,d,0,90);p.AddArc(x,y+h-d,d,d,90,90);p.CloseFigure();return p;
    }
    static void Label(Graphics g,string value,string face,float size,float x,float y,int shade) {
        using(var font=new Font(face,size,FontStyle.Regular,GraphicsUnit.Pixel))
        using(var brush=new SolidBrush(Color.FromArgb(shade,shade,shade)))
        using(var format=new StringFormat(StringFormat.GenericTypographic)){
            format.Alignment=StringAlignment.Center;format.LineAlignment=StringAlignment.Center;
            g.DrawString(value,font,brush,new PointF(x,y),format);
        }
    }
    static void Brand(Graphics g) {
        // Original TID mark from drive-model.js.
        var save=g.Save(); g.TranslateTransform(143,36);g.ScaleTransform(.8f,.8f);
        using(var path=new GraphicsPath()) {
            path.AddPolygon(new Point[]{new Point(3,0),new Point(41,0),new Point(38,8),new Point(25,8),
                new Point(25,36),new Point(15,36),new Point(15,8),new Point(0,8)});
            path.AddRectangle(new Rectangle(44,0,10,36));
            path.StartFigure();path.AddLine(61,0,79,0);path.AddBezier(79,0,92,0,100,6,100,18);
            path.AddBezier(100,18,100,30,92,36,79,36);path.AddLine(79,36,61,36);
            path.AddLine(61,36,61,14);path.AddLine(61,14,71,14);path.AddLine(71,14,71,28);
            path.AddLine(71,28,79,28);path.AddBezier(79,28,86,28,90,25,90,18);
            path.AddBezier(90,18,90,11,86,8,79,8);path.AddLine(79,8,58,8);path.CloseFigure();
            g.FillPath(Brushes.White,path);
        }
        g.Restore(save);Label(g,"Guard","Segoe UI",27,270,50,245);
    }
    static void Code(Graphics g,string code,double remaining) {
        const float left=51,right=397,top=136,bottom=222,r=43,mid=179;
        using(var contour=new GraphicsPath()) {
            contour.AddLine(224,top,right-r,top);
            contour.AddArc(right-2*r,top,2*r,2*r,-90,180);
            contour.AddLine(right-r,bottom,left+r,bottom);
            contour.AddArc(left,top,2*r,2*r,90,180);
            contour.AddLine(left+r,top,224,top);
            using(var basePen=new Pen(Color.FromArgb(53,53,56),2.6f))g.DrawPath(basePen,contour);
            contour.Flatten(null,.025f);
            var points=contour.PathPoints; float length=0;
            var parts=new float[points.Length];
            for(int i=1;i<points.Length;i++) {
                float dx=points[i].X-points[i-1].X,dy=points[i].Y-points[i-1].Y;
                length+=parts[i]=(float)Math.Sqrt(dx*dx+dy*dy);
            }
            float budget=length*(float)Math.Min(1,Math.Max(0,remaining));
            using(var line=new GraphicsPath())using(var pen=new Pen(Color.White,2.6f)){
                pen.StartCap=pen.EndCap=LineCap.Round;pen.LineJoin=LineJoin.Round;
                for(int i=1;i<points.Length&&budget>0;i++) {
                    if(parts[i]==0)continue;
                    float t=Math.Min(1,budget/parts[i]);PointF a=points[i-1],b=points[i];
                    line.AddLine(a.X,a.Y,a.X+(b.X-a.X)*t,a.Y+(b.Y-a.Y)*t);budget-=parts[i];
                }
                if(line.PointCount>0)g.DrawPath(pen,line);
            }
        }
        for(int i=0;i<6;i++)Label(g,code.Substring(i,1),"Segoe UI Semibold",44,224+(i-2.5f)*34+(i<3?-8:8),mid-2,252);
    }
    public static void Render(Graphics g,string pc,string code,double remaining,bool over,bool hot) {
        Render(g,pc,code,remaining,over,hot,false);
    }
    static void Render(Graphics g,string pc,string code,double remaining,bool over,bool hot,bool hostOnly) {
        g.SmoothingMode=SmoothingMode.AntiAlias;g.PixelOffsetMode=PixelOffsetMode.HighQuality;
        g.TextRenderingHint=System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
        g.Clear(Color.Black);
        using(var path=Round(.7f,.7f,W-1.4f,H-1.4f,23.5f))
        using(var bg=new LinearGradientBrush(new Rectangle(0,0,W,H),Color.FromArgb(17,17,19),Color.Black,90f))
        using(var stroke=new Pen(Color.FromArgb(56,56,60),1.2f)){
            g.FillPath(bg,path);g.DrawPath(stroke,path);
        }
        if(hot)using(var h=new SolidBrush(Color.FromArgb(45,45,48)))g.FillEllipse(h,391,13,40,40);
        using(var x=new Pen(Color.FromArgb(192,192,198),1.65f)){
            x.StartCap=x.EndCap=LineCap.Round;g.DrawLine(x,405,27,417,39);g.DrawLine(x,405,39,417,27);
        }
        Brand(g);
        Label(g,(hostOnly?"TID Host   ·   ":"Диск по USB   ·   ")+pc,"Segoe UI Semibold",pc.Length>18?15:19,224,102,223);
        if(over){
            Label(g,"Время истекло","Segoe UI Semibold",28,224,164,250);
            using(var button=Round(76,214,296,54,18))g.FillPath(Brushes.White,button);
            Label(g,"Запросить снова","Segoe UI Semibold",18,224,240,12);
        } else {
            Code(g,code,remaining);
            Label(g,"Сверьте код на KVM","Segoe UI Semibold",18,224,258,237);
            Label(g,"Если цифры совпадают, подтвердите свайпом","Segoe UI",15,224,282,168);
        }
    }
    protected override void OnPaint(PaintEventArgs e) {
        e.Graphics.ScaleTransform(scale,scale);
        Render(e.Graphics,pc,digits,1-clock.Elapsed.TotalSeconds/60,Expired,hover,HostOnly);
    }
    bool RetryArea(Point p){return Expired && p.X>=76*scale&&p.X<=372*scale&&p.Y>=214*scale&&p.Y<=268*scale;}
    bool CloseArea(Point p){return p.X>=389*scale&&p.Y<57*scale;}
    protected override void OnMouseMove(MouseEventArgs e) {
        bool hit=CloseArea(e.Location);
        if(hit!=hover){hover=hit;Invalidate();}
        Cursor=(hit||RetryArea(e.Location))?Cursors.Hand:Cursors.Default;
    }
    protected override void OnMouseLeave(EventArgs e){hover=false;Invalidate();}
    protected override void OnMouseClick(MouseEventArgs e){if(e.Button!=MouseButtons.Left)return;if(CloseArea(e.Location))Close();else if(RetryArea(e.Location))Retry=true;}
    protected override void OnKeyDown(KeyEventArgs e){if(e.KeyCode==Keys.Escape)Close();}
    protected override void WndProc(ref Message m){
        base.WndProc(ref m);
        if(m.Msg==0x84&&m.Result==(IntPtr)1){
            var p=PointToClient(Cursor.Position);
            if(p.Y<83*scale&&!CloseArea(p))m.Result=(IntPtr)2;
        }
    }
}
public static class PortableKvmUsb {
    public static Task<string> Poll(string endpoint,string source,X509Certificate2 pin,string body) {
        return Task.Run(()=>Post(endpoint,source,pin,body));
    }
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr window,int command);
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr window);
    public static bool Match(X509Certificate2 pin,X509Certificate cert,SslPolicyErrors errors) {
        if (cert==null || (errors & ~SslPolicyErrors.RemoteCertificateChainErrors)!=0) return false;
        return pin.GetRawCertDataString()==cert.GetRawCertDataString() &&
               DateTime.Now>=pin.NotBefore && DateTime.Now<=pin.NotAfter;
    }
    public static string Post(string endpoint,string source,X509Certificate2 pin,string body) {
        var req=(HttpWebRequest)WebRequest.Create(endpoint+"/tid/device");
        req.Proxy=null; req.AllowAutoRedirect=false; req.KeepAlive=false;
        req.Method="POST"; req.ContentType="application/json"; req.Timeout=6000; req.ReadWriteTimeout=6000;
        req.ServicePoint.BindIPEndPointDelegate=delegate(ServicePoint s,IPEndPoint remote,int n) {
            if(n!=0) throw new IOException("USB interface unavailable");
            return new IPEndPoint(IPAddress.Parse(source),0);
        };
        req.ServerCertificateValidationCallback=delegate(object o,X509Certificate c,X509Chain chain,SslPolicyErrors e) {
            return Match(pin,c,e);
        };
        byte[] bytes=Encoding.UTF8.GetBytes(body);
        req.ContentLength=bytes.Length;
        using(var stream=req.GetRequestStream()) stream.Write(bytes,0,bytes.Length);
        using(var resp=(HttpWebResponse)req.GetResponse()) {
            if(resp.StatusCode!=HttpStatusCode.OK || resp.ContentLength<1 || resp.ContentLength>16384)
                throw new IOException("Unexpected USB reply");
            using(var reader=new StreamReader(resp.GetResponseStream())) return reader.ReadToEnd();
        }
    }
}
'@
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $source = [string]$link.usb_host_ipv4
    $purpose=if ($HostOnly) {'host'} else {'usb'}
    $body = ConvertTo-Json -Compress -InputObject @{action=($purpose+'_begin');name=[Environment]::MachineName}
    do {
    $retry=$false
    $challenge = [PortableKvmUsb]::Post($endpoint,$source,$expected,$body) | ConvertFrom-Json
    if ($challenge.code -notmatch '^\d{6}$' -or $challenge.id -notmatch '^[a-f0-9]{32}$') { throw 'Unexpected USB request.' }
    $claim = ConvertTo-Json -Compress -InputObject @{action=($purpose+'_claim');id=$challenge.id;ticket=$challenge.ticket}
    $clock = [Diagnostics.Stopwatch]::StartNew()
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $windows = @()
    $oldDpi=[TidUsbPrompt]::DpiContext([IntPtr](-4))
    try {
        if ($ShowCode) { & $ShowCode $challenge.code }
        else { foreach ($display in [Windows.Forms.Screen]::AllScreens) {
            $window = [TidUsbPrompt]::new($display,[Environment]::MachineName,$challenge.code,$clock)
            $window.HostOnly=[bool]$HostOnly
            $windows += $window
            $window.Show()
            $null=[PortableKvmUsb]::ShowWindow($window.Handle,5)
            $window.BringToFront()
            $window.Refresh()
        }
        if (!$windows.Count) { throw 'No active display.' } }
        $poll=$null
        $next=1
        $answer=$null
        while ($true) {
            [Windows.Forms.Application]::DoEvents()
            if ($ShowCode -and [IO.File]::Exists((Join-Path (Split-Path -Parent $PSScriptRoot) 'cancel.request'))) { throw 'USB pairing cancelled.' }
            $elapsed=$clock.Elapsed.TotalSeconds
            foreach($window in $windows) {
                if (!$window.Visible -or ![PortableKvmUsb]::IsWindowVisible($window.Handle)) { throw 'USB pairing cancelled.' }
                if ($window.Retry) { $retry=$true }
                $window.Expired=($elapsed -ge 60 -and !$poll)
                $window.Invalidate()
            }
            if ($retry) { break }
            if ($poll -and $poll.IsCompleted) {
                try { $answer=$poll.GetAwaiter().GetResult() | ConvertFrom-Json }
                catch { if ($elapsed -lt 58) { throw }; $answer=$null }
                $poll=$null
                if ($answer -and $answer.wait -eq $false) {
                    if ($HostOnly) {
                        if ($answer.host.host_id -cne $challenge.id -or $answer.monitor -cnotmatch '^[A-Za-z0-9_-]{64}$' -or
                            $answer.host.usb_host_ipv4 -ne $link.usb_host_ipv4 -or $answer.host.usb_kvm_ipv4 -ne $link.usb_kvm_ipv4) {throw 'Wrong host grant'}
                        return $answer
                    }
                    if ($answer.access -cnotmatch '^TID[A-F0-9]{24}$' -or $answer.secret -cnotmatch '^[A-Za-z0-9_-]{48}$') { throw 'Invalid USB reply.' }
                    $s3 = [pscustomobject]@{endpoint=$endpoint;bucket='kvm';prefix='Portable KVM';region=$region;usb_id=$challenge.id;access_key_id=$answer.access;secret_access_key=$answer.secret}
                    $Device | Add-Member -NotePropertyName s3 -NotePropertyValue $s3 -Force
                    return
                }
            }
            if (!$poll -and $elapsed -lt 59.9 -and $elapsed -ge $next) {
                $poll=[PortableKvmUsb]::Poll($endpoint,$source,$expected,$claim)
                $next=$elapsed+1.15
            }
            if (($ShowCode -and $elapsed -ge 60 -and !$poll) -or $elapsed -gt 120) { throw 'USB approval expired.' }
            Start-Sleep -Milliseconds 32
        }
    } finally {
        foreach($window in $windows) { $window.Dispose() }
        if ($oldDpi -ne [IntPtr]::Zero) { $null=[TidUsbPrompt]::DpiContext($oldDpi) }
        if (!$retry) { $expected.Dispose() }
    }
    } while ($retry)
}

function Get-KvmProperty($Object, [string]$Name, $Default = $null) {
    if ($null -ne $Object) {
        if ($Object -is [Collections.IDictionary]) {
            if ($Object.Contains($Name)) { return $Object[$Name] }
            return $Default
        }
        $property = $Object.PSObject.Properties[$Name]
        if ($null -ne $property) { return $property.Value }
    }
    return $Default
}

function Get-KvmRoot {
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is unavailable. Run as the signed-in Windows user.' }
    return (Join-Path $env:LOCALAPPDATA 'PortableKVM')
}

function Test-KvmAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-KvmOrdinaryUser {
    if (Test-KvmAdministrator) {
        throw 'Run this connector as your normal Windows user. It requests elevation separately for the driver and USB firewall rule.'
    }
}

function Assert-KvmNoReparsePath([string]$Path) {
    $current = [IO.Path]::GetFullPath($Path)
    while ($current) {
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw ('Reparse-point paths are not permitted here: ' + $current)
            }
        }
        $parent = [IO.Directory]::GetParent($current)
        if ($null -eq $parent) { break }
        $current = $parent.FullName
    }
}

function Protect-KvmDirectory([string]$Path) {
    Assert-KvmNoReparsePath $Path
    if (-not (Test-Path -LiteralPath $Path)) { $null = [IO.Directory]::CreateDirectory($Path) }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($sid)
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $propagate = [Security.AccessControl.PropagationFlags]::None
    $allow = [Security.AccessControl.AccessControlType]::Allow
    foreach ($principal in @($sid, $systemSid)) {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($principal, 'FullControl', $inherit, $propagate, $allow)
        $null = $acl.AddAccessRule($rule)
    }
    [IO.Directory]::SetAccessControl($Path, $acl)
}

function Initialize-KvmDirectories([string]$Root) {
    Protect-KvmDirectory $Root
    foreach ($name in @('bin', 'scripts', 'runtime', 'logs', 'cache', 'packages', 'previous')) {
        Protect-KvmDirectory (Join-Path $Root $name)
    }
}

function Write-KvmBytesAtomic([string]$Path, [byte[]]$Bytes) {
    Assert-KvmNoReparsePath $Path
    $temporary = $Path + '.tmp-' + [Guid]::NewGuid().ToString('N')
    try {
        [IO.File]::WriteAllBytes($temporary, $Bytes)
        # Windows PowerShell 5.1 coerces $null to an empty string for this .NET
        # string parameter. Pass an actual null backup path to File.Replace.
        if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($temporary, $Path, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temporary, $Path) }
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
    }
}

function Write-KvmJson([string]$Path, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 30 -Compress
    Write-KvmBytesAtomic $Path ([Text.Encoding]::UTF8.GetBytes($json))
}

function Read-KvmJson([string]$Path) {
    return (ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)))
}

function Write-KvmProtectedJson([string]$Path, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 30 -Compress
    $clear = [Text.Encoding]::UTF8.GetBytes($json)
    try {
        $protected = [Security.Cryptography.ProtectedData]::Protect($clear, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
        Write-KvmBytesAtomic $Path $protected
    } finally { [Array]::Clear($clear, 0, $clear.Length) }
}

function Read-KvmProtectedJson([string]$Path) {
    $clear = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($Path), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    try { return (ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($clear))) }
    finally { [Array]::Clear($clear, 0, $clear.Length) }
}

function New-KvmSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes); return [Convert]::ToBase64String($bytes) }
    finally { $rng.Dispose() }
}

function Get-KvmStableId([string]$Value) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value))).Replace('-', '').Substring(0, 20).ToLowerInvariant()) }
    finally { $sha.Dispose() }
}

function Assert-KvmHttpsUrl([string]$Value) {
    $uri = $null
    if (-not [Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri) -or $uri.Scheme -ne 'https' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment) {
        throw 'An HTTPS URL without embedded credentials, query, or fragment is required.'
    }
    return $uri
}

function Assert-KvmBundle($Bundle) {
    if ([int](Get-KvmProperty $Bundle 'schema' 0) -ne 1) { throw 'Unsupported pairing bundle schema.' }
    if ([string](Get-KvmProperty $Bundle 'device_id' '') -notmatch '^[A-Za-z0-9._-]{1,128}$') { throw 'Invalid device identifier.' }
    $label = [string](Get-KvmProperty $Bundle 'label' '')
    if (-not $label -or $label.Length -gt 100 -or $label -match '[\\/:*?"<>|=\x00-\x1f]' -or $label -match '[. ]$') { throw 'Invalid Windows device label.' }
    $s3 = Get-KvmProperty $Bundle 's3'
    if ($null -eq $s3) {
        if (!(Get-KvmProperty $Bundle 'host')) { throw 'A USB host or an Explorer connection is required.' }
    } else {
        $null = Assert-KvmHttpsUrl ([string](Get-KvmProperty $s3 'endpoint' ''))
        if ([string](Get-KvmProperty $s3 'bucket' '') -ne 'kvm') { throw 'The Windows connector requires the kvm namespace bucket.' }
        foreach ($name in @('access_key_id', 'secret_access_key')) {
            $value = [string](Get-KvmProperty $s3 $name '')
            if (-not $value -or $value -match '[\x00-\x1f]') { throw ('Missing or invalid S3 ' + $name + '.') }
        }
        $prefix = [string](Get-KvmProperty $s3 'prefix' $label)
        if (-not $prefix -or $prefix -match '["\r\n]' -or $prefix.StartsWith('/') -or ($prefix.Split('/') -contains '..')) { throw 'Invalid device namespace prefix.' }
    }
    $hostConfig = Get-KvmProperty $Bundle 'host'
    if ($null -ne $hostConfig) {
        if ([string](Get-KvmProperty $hostConfig 'host_id' '') -notmatch '^[A-Za-z0-9._-]{1,128}$') { throw 'Invalid host identifier.' }
        foreach ($name in @('usb_host_ipv4', 'usb_kvm_ipv4')) {
            $address = $null
            if (-not [Net.IPAddress]::TryParse([string](Get-KvmProperty $hostConfig $name ''), [ref]$address) -or $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or [Net.IPAddress]::IsLoopback($address) -or $address.ToString() -eq '0.0.0.0') { throw ('Invalid ' + $name + '.') }
        }
        if ([int](Get-KvmProperty $hostConfig 'port' 28507) -ne 28507) { throw 'Unexpected USB bridge port.' }
        foreach ($name in @('username', 'password', 'tls_pfx_base64', 'tls_pfx_password')) {
            if (-not [string](Get-KvmProperty $hostConfig $name '')) { throw ('Missing host ' + $name + '.') }
        }
    }
}

function ConvertTo-KvmProcessArgument([string]$Value) {
    # Win32 CommandLineToArgvW quoting; no shell expansion, even for spaces or quotes.
    if ($Value -and $Value -notmatch '[\s"]') { return $Value }
    $builder = New-Object Text.StringBuilder
    $null = $builder.Append([char]34)
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq [char]92) { $slashes++; continue }
        if ($character -eq [char]34) {
            $null = $builder.Append([char]92, (2 * $slashes + 1))
            $null = $builder.Append([char]34)
        } else {
            if ($slashes -gt 0) { $null = $builder.Append([char]92, $slashes) }
            $null = $builder.Append($character)
        }
        $slashes = 0
    }
    if ($slashes -gt 0) { $null = $builder.Append([char]92, (2 * $slashes)) }
    $null = $builder.Append([char]34)
    return $builder.ToString()
}

function Start-KvmProcess([string]$Executable, [string[]]$Arguments, [hashtable]$Environment = @{}, [switch]$Visible) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $Executable
    $info.Arguments = (($Arguments | ForEach-Object { ConvertTo-KvmProcessArgument $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = -not $Visible
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Executable)
    if ([IO.Path]::GetFileName($Executable) -ieq 'rclone.exe') {
        foreach ($key in @($info.EnvironmentVariables.Keys)) {
            if ([string]$key -like 'RCLONE_*' -or [string]$key -like 'AWS_*') { $info.EnvironmentVariables.Remove([string]$key) }
        }
    }
    foreach ($key in $Environment.Keys) { $info.EnvironmentVariables[$key] = [string]$Environment[$key] }
    $process = [Diagnostics.Process]::Start($info)
    if ($null -eq $process) { throw ('Unable to start ' + [IO.Path]::GetFileName($Executable)) }
    return $process
}

function Get-KvmProcessRecord($Process) {
    return @{ pid = $Process.Id; started_utc = $Process.StartTime.ToUniversalTime().ToString('o'); executable = $Process.MainModule.FileName }
}

function Get-KvmOwnedProcess($Record) {
    if ($null -eq $Record) { return $null }
    try {
        $process = Get-Process -Id ([int]$Record.pid) -ErrorAction Stop
        if ($process.StartTime.ToUniversalTime().ToString('o') -ne [string]$Record.started_utc) { return $null }
        if (-not [string]::Equals($process.MainModule.FileName, [string]$Record.executable, [StringComparison]::OrdinalIgnoreCase)) { return $null }
        return $process
    } catch { return $null }
}

function Get-KvmFreePort {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    try { $listener.Start(); return $listener.LocalEndpoint.Port }
    finally { $listener.Stop() }
}

function Get-KvmDriveLetter([string]$Preferred = 'K:') {
    $used = @([IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 2).ToUpperInvariant() })
    $choices = @($Preferred) + @('K:', 'Z:', 'Y:', 'X:', 'W:', 'V:', 'U:', 'T:', 'S:', 'R:', 'Q:', 'P:', 'O:', 'N:', 'M:', 'L:')
    foreach ($choice in $choices | Select-Object -Unique) {
        if ($choice -match '^[K-Z]:$' -and $choice -notin $used) { return $choice }
    }
    throw 'No free drive letter is available for KVM.'
}

function Invoke-KvmRc($Profile, [string]$Method, $Body = @{}) {
    if ($Method -notmatch '^[a-z/-]+$') { throw 'Invalid local control method.' }
    $request = [Net.HttpWebRequest]::Create('http://127.0.0.1:' + [int]$Profile.rc.port + '/' + $Method)
    $request.Proxy = $null
    $request.Method = 'POST'
    $request.Timeout = 4000
    $request.ReadWriteTimeout = 4000
    $request.ContentType = 'application/json'
    $auth = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$Profile.rc.username + ':' + [string]$Profile.rc.password))
    $request.Headers['Authorization'] = 'Basic ' + $auth
    $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Body -Compress))
    $request.ContentLength = $bytes.Length
    $stream = $request.GetRequestStream()
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
    $response = $request.GetResponse()
    try {
        $reader = New-Object IO.StreamReader($response.GetResponseStream())
        try { return (ConvertFrom-Json -InputObject $reader.ReadToEnd()) } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Test-KvmMountIdle($Profile, $Record) {
    if ($null -eq (Get-KvmOwnedProcess $Record)) { return $true }
    try {
        $identity = Invoke-KvmRc $Profile 'core/pid'
        if ([int]$identity.pid -ne [int]$Record.pid) { return $false }
        $stats = Invoke-KvmRc $Profile 'vfs/stats'
        $cache = Get-KvmProperty $stats 'diskCache'
        if ($null -eq $cache) { return $false }
        return ([int]$cache.uploadsInProgress -eq 0 -and [int]$cache.uploadsQueued -eq 0 -and [int]$cache.erroredFiles -eq 0)
    } catch { return $false }
}

function Stop-KvmMountIfIdle($Profile, $Record) {
    $process = Get-KvmOwnedProcess $Record
    if ($null -eq $process) { return $true }
    if (-not (Test-KvmMountIdle $Profile $Record)) { return $false }
    try { $null = Invoke-KvmRc $Profile 'core/quit' @{ exitCode = 0 } } catch { }
    return $process.WaitForExit(6000)
}

function Stop-KvmHostBridgeIfIdle([string]$Root, $Device, $Process) {
    try {
    if ($null -eq $Process -or $Process.HasExited) { return $true }
    $hostConfig = Get-KvmProperty $Device 'host'
    if ($null -eq $hostConfig) { return $false }
    $expectedExe = Join-Path $Root 'bin\KvmHostBridge.exe'
    if (-not [string]::Equals($Process.MainModule.FileName, $expectedExe, [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $stateDir = Join-Path $Root ('runtime\host-' + (Get-KvmStableId ([string]$hostConfig.host_id)))
    if (-not [string]::Equals([IO.Path]::GetFullPath([string]$hostConfig.state_directory), [IO.Path]::GetFullPath($stateDir), [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $lifecyclePath = Join-Path $stateDir 'bridge-lifecycle.json'
    Assert-KvmNoReparsePath $lifecyclePath
    if (-not (Test-Path -LiteralPath $lifecyclePath) -or (Get-Item -LiteralPath $lifecyclePath).Length -gt 4096) { return $false }
    $lifecycle = Read-KvmJson $lifecyclePath
    if ([int](Get-KvmProperty $lifecycle 'schema' 0) -ne 1 -or [int](Get-KvmProperty $lifecycle 'pid' 0) -ne $Process.Id -or [string](Get-KvmProperty $lifecycle 'started_utc' '') -ne $Process.StartTime.ToUniversalTime().ToString('o') -or [string](Get-KvmProperty $lifecycle 'instance' '') -notmatch '^[a-f0-9]{32}$') { return $false }
    Write-KvmJson (Join-Path $stateDir 'bridge-stop.request') @{ pid = $Process.Id; started_utc = [string]$lifecycle.started_utc; instance = [string]$lifecycle.instance }
    # The bridge stops accepting requests, then drains request and publication
    # workers before disposing its Schannel certificate. Never force it down.
    return $Process.WaitForExit(1000)
    } catch {
        try { if ($null -ne $Process -and $Process.HasExited) { return $true } } catch { }
        return $false
    }
}

function Get-KvmUsbAdapter($HostConfig) {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress ([string]$HostConfig.usb_host_ipv4) -ErrorAction SilentlyContinue)
    foreach ($address in $addresses) {
        $adapter = Get-NetAdapter -InterfaceIndex $address.InterfaceIndex -ErrorAction SilentlyContinue
        if ($null -eq $adapter -or $adapter.Status -ne 'Up') { continue }
        $expected = [string](Get-KvmProperty $HostConfig 'usb_interface_guid' '')
        if ($expected) {
            if ([string]$adapter.InterfaceGuid -eq $expected) { return $adapter }
            continue
        }
        $cim = Get-CimInstance Win32_NetworkAdapter -Filter ('InterfaceIndex=' + $address.InterfaceIndex) -ErrorAction SilentlyContinue
        if ($null -ne $cim -and [string]$cim.PNPDeviceID -like 'USB\*') { return $adapter }
        if ([string]$adapter.InterfaceDescription -match '(?i)NCM|RNDIS|Remote NDIS|NanoKVM|USB.*Ethernet') { return $adapter }
    }
    return $null
}

function Get-KvmApprovedRoots([string]$MountDrive,[switch]$Details) {
    $roots = @()
    foreach ($disk in @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2 OR DriveType=3')) {
        if ([string]$disk.DeviceID -eq $MountDrive -or -not $disk.VolumeSerialNumber -or $null -eq $disk.Size) { continue }
        $rootPath = [string]$disk.DeviceID + '\'
        try { Assert-KvmNoReparsePath $rootPath } catch { continue }
        # Do not re-export NanoKVM's USB mass-storage image back into itself.
        if ([string]$disk.VolumeName -match '(?i)NanoKVM|Portable.?KVM|Timenti.?KVM|^TID_HOST$') { continue }
        $letter = ([string]$disk.DeviceID).TrimEnd(':')
        $roots += @{ id = 'v2' + [Guid]::NewGuid().ToString('N').Substring(0,24); label = $letter; display_label = [string]$disk.DeviceID; path = $rootPath; volumeSerial = [string]$disk.VolumeSerialNumber; writable = $true }
        if ($Details) {$roots[-1].description=('{0:N0} ГБ свободно из {1:N0} ГБ' -f ($disk.FreeSpace/1GB),($disk.Size/1GB))}
    }
    return $roots
}

function Write-KvmStatus([string]$Root, $Value) {
    $Value.updated_utc = [DateTime]::UtcNow.ToString('o')
    Write-KvmJson (Join-Path $Root 'runtime\status.json') $Value
}
