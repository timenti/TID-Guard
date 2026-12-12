using System;
using System.Drawing;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;

// A foreground controller. No network listener, service, autostart or display changes.
sealed class TidPanel : Form
{
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    readonly ComboBox output = new ComboBox(), input = new ComboBox();
    readonly Label status = new Label();
    readonly Timer timer = new Timer { Interval = 1500 };
    Screen[] displays = new Screen[0];
    string layout;
    NanoKvmProjector projector;
    static readonly Color Ink = Color.FromArgb(242,243,245), Soft = Color.FromArgb(171,176,186);

    T Place<T>(T c, int x, int y, int w, int h, string label) where T : Control {
        c.SetBounds(x,y,w,h);
        c.Text = label;
        Controls.Add(c);
        return c;
    }
    void ActionButton(int x, string text, EventHandler action) {
        Button b = Place(new Button(), x, 246, 145, 44, text);
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderColor = Color.FromArgb(77,80,87);
        b.BackColor = Color.FromArgb(36,38,43);
        b.Click += action;
    }
    static string LayoutKey() {
        return string.Join("|", Screen.AllScreens.Select(s => s.DeviceName + s.Bounds + s.Primary));
    }
    void StopProjection() {
        if(projector != null) projector.Dispose();
        projector = null;
        status.Text = "Передача остановлена";
    }
    void Reload() {
        StopProjection();
        input.Items.Clear();
        output.Items.Clear();
        layout = LayoutKey();
        displays = Screen.AllScreens;
        foreach(Screen s in displays) {
            string label = s.DeviceName + "    " + s.Bounds.Width + " × " + s.Bounds.Height +
                           (s.Primary ? "   ·   основной" : "");
            input.Items.Add(label);
            output.Items.Add(label);
        }
        status.Text = displays.Length < 2 ? "Включите расширение экрана в Windows" : "Выберите два разных экрана";
    }
    void Project(object sender, EventArgs e) {
        StopProjection();
        if(layout != LayoutKey()) {Reload(); return;}
        int dst = output.SelectedIndex, src = input.SelectedIndex;
        if(dst < 0 || src < 0 || dst == src) {status.Text = "Выберите два разных экрана"; return;}
        if(displays[dst].Bounds.IntersectsWith(Bounds)) {
            status.Text = "Перенесите эту панель с выхода HDMI на другой экран"; return;
        }
        try {
            projector = new NanoKvmProjector(displays[dst].Bounds);
            projector.Show(displays[src].Bounds);
            status.Text = "Передача активна    ·    Esc для остановки";
        } catch {StopProjection(); status.Text = "Windows не смогла включить проекцию";}
    }
    TidPanel() {
        Text = "TID Guard   /   NanoKVM Pro";
        ClientSize = new Size(520,360);
        BackColor = Color.FromArgb(14,15,18);
        ForeColor = Ink;
        Font = new Font("Segoe UI", 11);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Place(new Label(),26,18,470,40,"TID   /   Мониторы").Font = new Font("Segoe UI",18,FontStyle.Bold);
        Place(new Label(),26,77,470,26,"Выход HDMI, подключённый к NanoKVM").ForeColor = Soft;
        Place(output,26,106,468,32,"");
        Place(new Label(),26,157,470,26,"Какой экран показать").ForeColor = Soft;
        Place(input,26,186,468,32,"");
        input.DropDownStyle = output.DropDownStyle = ComboBoxStyle.DropDownList;
        ActionButton(26,"Показать",Project);
        ActionButton(187,"Стоп",delegate {StopProjection();});
        ActionButton(349,"Обновить",delegate {Reload();});
        Place(status,26,305,470,48,"").ForeColor = Soft;
        KeyPreview = true;
        KeyDown += delegate(object sender, KeyEventArgs key) {if(key.KeyCode == Keys.Escape) StopProjection();};
        timer.Tick += delegate {if(layout != LayoutKey()) Reload();};
        FormClosed += delegate {timer.Dispose(); StopProjection();};
        Reload();
        timer.Start();
    }
    [STAThread] static void Main(string[] args) {
        if(args.Length == 1 && args[0] == "--check") return;
        try {SetProcessDpiAwarenessContext(new IntPtr(-4));} catch(EntryPointNotFoundException) {}
        Application.EnableVisualStyles();
        Application.Run(new TidPanel());
    }
}
