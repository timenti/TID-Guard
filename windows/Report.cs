using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// A one-shot local dialog. No commands or executable content from the remote peer.
static class Report {
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static bool Private(IPAddress ip) {
        byte[] b = ip.GetAddressBytes();
        return b.Length == 4 && (b[0] == 10 || (b[0] == 172 && b[1] >= 16 && b[1] <= 31)
                                || (b[0] == 192 && b[1] == 168));
    }
    static string ReadTicket() {
        Console.Write("Paste the one-time code from YOUR KVM terminal. Press Enter: ");
        StringBuilder text = new StringBuilder();
        while(text.Length < 1500) {
            var key = Console.ReadKey(true);
            if(key.Key == ConsoleKey.Enter) return text.ToString();
            if(key.Key == ConsoleKey.Escape) return "";
            if(key.Key == ConsoleKey.Backspace) { if(text.Length > 0) text.Length--; }
            else if(!char.IsControl(key.KeyChar)) text.Append(key.KeyChar);
        }
        throw new FormatException();
    }
    static bool Agree(string message) {
        return MessageBox.Show(message, "TID Guard", MessageBoxButtons.YesNo,
            MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
    }
    static byte[] SelectImage(Screen screen, string host) {
        if(!Agree("Снять один кадр " + screen.DeviceName + " для просмотра перед отправкой?")) return null;
        System.Threading.Thread.Sleep(300);
        Rectangle b = screen.Bounds;
        using(var image = new Bitmap(b.Width,b.Height))
        using(var g = Graphics.FromImage(image))
        using(var preview = new Form { Width=900, Height=610, Text="Предпросмотр · TID Guard" })
        using(var stream = new MemoryStream()) {
            g.CopyFromScreen(b.Location, Point.Empty, b.Size);
            preview.Controls.Add(new PictureBox { Dock=DockStyle.Fill, SizeMode=PictureBoxSizeMode.Zoom, Image=image });
            preview.Controls.Add(new Button { Text="Отправить один кадр на " + host, Dock=DockStyle.Bottom,
                                              Height=50, DialogResult=DialogResult.OK });
            if(preview.ShowDialog() != DialogResult.OK) return null;
            image.Save(stream,ImageFormat.Jpeg);
            if(stream.Length > 2*1024*1024) throw new InvalidDataException();
            return stream.ToArray();
        }
    }
    static void Upload(IPAddress ip, string path, string pin, byte[] payload) {
        using(var client = new TcpClient(AddressFamily.InterNetwork)) {
            client.SendTimeout = client.ReceiveTimeout = 15000;
            client.Connect(ip,28444);
            using(var tls = new SslStream(client.GetStream(),false,(s,cert,chain,errors) => {
                if(cert == null) return false;
                using(var hash = SHA256.Create()) {
                    return BitConverter.ToString(hash.ComputeHash(cert.GetRawCertData())).Replace("-","")
                        .Equals(pin,StringComparison.OrdinalIgnoreCase);
                }
            })) {
                tls.AuthenticateAsClient(ip.ToString(),null,SslProtocols.Tls12,false);
                var header = Encoding.ASCII.GetBytes("PUT "+path+" HTTP/1.1\r\nHost: "+ip+
                    ":28444\r\nConnection: close\r\nContent-Type: application/octet-stream\r\nContent-Length: "+
                    payload.Length+"\r\n\r\n");
                tls.Write(header,0,header.Length);
                tls.Write(payload,0,payload.Length);
                tls.Flush();
                string status = new StreamReader(tls).ReadLine();
                if(status == null || !Regex.IsMatch(status,@"^HTTP/1\.[01] 2[0-9]{2} ")) throw new IOException();
            }
        }
    }
    [STAThread] static int Main() {
        try {
            try {SetProcessDpiAwarenessContext(new IntPtr(-4));} catch(EntryPointNotFoundException) {}
            string code = ReadTicket();
            if(code.Length == 0) return 0;
            var ticket = Json.Deserialize<string[]>(Encoding.UTF8.GetString(Convert.FromBase64String(code)));
            if(ticket.Length != 3 || !Regex.IsMatch(ticket[2],"^[0-9a-f]{64}$")) throw new FormatException();
            var uri = new Uri(ticket[1]);
            var ip = IPAddress.Parse(uri.Host);
            if(!Private(ip) || uri.Scheme!="https" || uri.Port!=28444 || uri.UserInfo.Length!=0 ||
               !Regex.IsMatch(uri.PathAndQuery,@"^/transfer/[a-zA-Z0-9_-]{32}$")) throw new FormatException();
            Screen[] screens = Screen.AllScreens;
            byte[] data;
            if(ticket[0]=="monitors") {
                data=Encoding.UTF8.GetBytes(Json.Serialize(screens.Select((s,i)=>new {
                    number=i+1,width=s.Bounds.Width,height=s.Bounds.Height}).ToArray()));
                if(!Agree("Отправить только номера и размеры экранов на USB-адрес " + ip + "?")) return 0;
            } else if(ticket[0]=="monitor_capture") {
                Console.WriteLine("\nUSB target: " + ip);
                for(int i=0;i<screens.Length;i++) Console.WriteLine((i+1)+"  "+screens[i].DeviceName);
                Console.Write("Choose one screen number: ");
                int index = int.Parse(Console.ReadLine())-1;
                data=SelectImage(screens[index], ip.ToString());
                if(data==null) return 0;
            } else throw new FormatException();
            Upload(ip,uri.AbsolutePath,ticket[2],data);
            Console.WriteLine("Sent.");
            return 0;
        } catch(Exception) {
            Console.Error.WriteLine("Check the USB link, selected display, 2 MiB limit and ticket validity.");
            return 1;
        }
    }
}
