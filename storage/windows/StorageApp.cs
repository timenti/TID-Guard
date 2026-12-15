// Portable KVM Storage, Windows desktop bridge. .NET Framework 4.8, C# 5.
// The web origin never receives local credentials or arbitrary filesystem access.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PortableKVM
{
    internal static class Program
    {
        [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr context);
        [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                var options = Arguments(args);
                string report;
                if (options.TryGetValue("--self-test-report", out report)) return BridgePaths.SelfTest(report);
                string root;
                if (!options.TryGetValue("--mount-root", out root)) throw new ArgumentException("Откройте KVM Storage из меню «Пуск» после подключения Windows.");
                string origin;
                if (!options.TryGetValue("--origin", out origin)) origin = BridgePaths.AllowedOrigin;
                if (!BridgePaths.IsOrigin(origin)) throw new ArgumentException("Адрес хранилища не разрешён.");
                root = BridgePaths.MountRoot(root);
                try { SetProcessDpiAwarenessContext(new IntPtr(-4)); }
                catch (EntryPointNotFoundException) { SetProcessDPIAware(); }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new StorageWindow(root));
                return 0;
            }
            catch (Exception error)
            {
                MessageBox.Show(error.Message, "KVM Storage", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 1;
            }
        }

        private static Dictionary<string, string> Arguments(string[] args)
        {
            var result = new Dictionary<string, string>(StringComparer.Ordinal);
            for (int i = 0; i < args.Length; i += 2)
            {
                if (i + 1 >= args.Length || result.ContainsKey(args[i])) throw new ArgumentException("Неверные параметры запуска KVM Storage.");
                if (args[i] != "--mount-root" && args[i] != "--origin" && args[i] != "--self-test-report") throw new ArgumentException("Неизвестный параметр запуска KVM Storage.");
                result.Add(args[i], args[i + 1]);
            }
            return result;
        }
    }

    internal static class BridgePaths
    {
        internal const string AllowedOrigin = "https://storage.example.invalid";
        internal static bool IsOrigin(string value)
        {
            Uri uri;
            return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == "https" &&
                String.Equals(uri.Host, "storage.example.invalid", StringComparison.OrdinalIgnoreCase) &&
                uri.Port == 443 && String.IsNullOrEmpty(uri.UserInfo);
        }

        internal static string MountRoot(string value)
        {
            if (value == null || !Regex.IsMatch(value, @"^[A-Za-z]:[\\/]?$")) throw new ArgumentException("Не найден сетевой диск KVM. Откройте подключение Windows заново.");
            return Char.ToUpperInvariant(value[0]) + @":\";
        }

        internal static string[] Parts(string path, bool allowTrailingSlash)
        {
            if (String.IsNullOrEmpty(path) || path.Length > 4096 || path.IndexOf('\\') >= 0) throw new ArgumentException("Неверный путь выбранного объекта.");
            if (allowTrailingSlash) path = path.TrimEnd('/');
            string[] parts = path.Split('/');
            foreach (string part in parts)
            {
                if (String.IsNullOrEmpty(part) || part == "." || part == ".." ||
                    part.EndsWith(".", StringComparison.Ordinal) || part.EndsWith(" ", StringComparison.Ordinal) ||
                    part.Any(c => c < 32 || "<>:\"|?*".IndexOf(c) >= 0) ||
                    Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", RegexOptions.IgnoreCase))
                    throw new ArgumentException("Имя выбранного файла или папки недоступно в Проводнике Windows.");
            }
            return parts;
        }

        internal static string Resolve(string root, string volume, string namespacePath, string path)
        {
            root = MountRoot(root);
            string[] space = Parts(namespacePath, true);
            bool validSpace = space[0] == "Portable KVM" &&
                ((volume == "builtin" && space.Length == 3 && space[1] == "KVM" && space[2] == "Встроенный накопитель") ||
                 (volume == "sd" && space.Length == 3 && space[1] == "KVM" && space[2] == "SD-карта") ||
                 (volume != null && Regex.IsMatch(volume, @"^host_[a-f0-9]{32}_[A-Za-z0-9_-]+$") && space.Length == 3 && !space[1].Equals("KVM",StringComparison.OrdinalIgnoreCase) && Regex.IsMatch(space[2], @"^[A-Z]$")));
            if (!validSpace) throw new ArgumentException("Этот накопитель не входит в подключение KVM.");
            string[] item = Parts(path, false);
            string full = Path.GetFullPath(Path.Combine(root, String.Join(Path.DirectorySeparatorChar.ToString(), space.Concat(item))));
            if (!full.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("Путь выходит за пределы KVM.");
            return full;
        }

        internal static int SelfTest(string reportPath)
        {
            var passed = new List<string>();
            try
            {
                if (!IsOrigin(AllowedOrigin + "/files") || IsOrigin("https://storage.example.invalid.evil.example/") || IsOrigin("http://storage.example.invalid/") || IsOrigin("https://storage.example.invalid:8443/") || IsOrigin("https://user@storage.example.invalid/")) throw new Exception("Origin validation failed.");
                passed.Add("exact HTTPS origin and port");
                string root = @"K:\";
                if (Resolve(root, "builtin", "Portable KVM/KVM/Встроенный накопитель/", "Фото/Тест.png") != @"K:\Portable KVM\KVM\Встроенный накопитель\Фото\Тест.png") throw new Exception("Builtin namespace mapping failed.");
                string host = "host_" + new string('a', 32) + "_C";
                if (!Resolve(root, host, "Portable KVM/My PC/C", "Документы/Пустая папка").StartsWith(root, StringComparison.Ordinal)) throw new Exception("Host namespace mapping failed.");
                passed.Add("Unicode files, directories and host namespace");
                foreach (string bad in new[] { "../secret", "/secret", @"C:\secret", "a/../../secret", "a\\secret", "a:stream", "a/CON.txt", "a/NUL", "a/trailing.", "a/trailing ", "a//b", "a/\0b" })
                {
                    bool rejected = false;
                    try { Resolve(root, "builtin", "Portable KVM/KVM/Встроенный накопитель", bad); }
                    catch (ArgumentException) { rejected = true; }
                    if (!rejected) throw new Exception("Unsafe path accepted.");
                }
                passed.Add("traversal, absolute paths, ADS, device names and invalid segments rejected");
                foreach (string bad in new[] { "Portable KVM/Other", "Portable KVM/KVM/Встроенный накопитель/../Secrets", "Other/Встроенный накопитель" })
                {
                    bool rejected = false;
                    try { Resolve(root, "builtin", bad, "file.txt"); }
                    catch (ArgumentException) { rejected = true; }
                    if (!rejected) throw new Exception("Unsafe namespace accepted.");
                }
                passed.Add("unknown namespace rejected");
                File.WriteAllText(reportPath, new JavaScriptSerializer().Serialize(new { ok = true, checks = passed, scope = "path/origin validation; native dragging requires interactive Windows test" }), new UTF8Encoding(false));
                return 0;
            }
            catch (Exception error)
            {
                File.WriteAllText(reportPath, new JavaScriptSerializer().Serialize(new { ok = false, checks = passed, error = error.Message }), new UTF8Encoding(false));
                return 2;
            }
        }
    }

    internal sealed class StorageWindow : Form
    {
        [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

        private readonly string mountRoot;
        private readonly WebView2 browser;
        private readonly Label status;
        private readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 1024 * 1024, RecursionLimit = 12 };
        private bool mounted;
        private bool dragging;
        private bool disposed;
        private Task<bool> mountProbe;
        private bool mountProbeConsumed = true;

        internal StorageWindow(string root)
        {
            mountRoot = root;
            Text = "KVM Storage";
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1240, 850);
            MinimumSize = new Size(800, 550);
            AutoScaleMode = AutoScaleMode.Dpi;
            BackColor = Color.FromArgb(25, 25, 25);
            ForeColor = Color.Gainsboro;
            status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter, Text = "Открываем KVM Storage…", Font = new Font("Segoe UI", 12) };
            browser = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = BackColor, Visible = false };
            Controls.Add(browser);
            Controls.Add(status);
            Shown += async delegate { await Initialize(); };
            FormClosed += delegate { disposed = true; browser.Dispose(); };
            HandleCreated += delegate { try { int value = 1; DwmSetWindowAttribute(Handle, 20, ref value, sizeof(int)); } catch (DllNotFoundException) { } };
        }

        private async Task Initialize()
        {
            try
            {
                CoreWebView2Environment.GetAvailableBrowserVersionString(null);
                string dataRoot = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PortableKVM", "WebView2");
                var environment = await CoreWebView2Environment.CreateAsync(null, dataRoot, null);
                if (disposed) return;
                await browser.EnsureCoreWebView2Async(environment);
                var core = browser.CoreWebView2;
                core.Settings.IsWebMessageEnabled = true;
                core.Settings.AreHostObjectsAllowed = false;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.IsStatusBarEnabled = true;
                core.WebMessageReceived += MessageReceived;
                core.NavigationStarting += NavigationStarting;
                core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs args) { args.Handled = true; OpenWebLink(args.Uri); };
                core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs args)
                {
                    if (!args.IsSuccess && !disposed) ShowLoadError("Не удалось открыть хранилище. Проверьте подключение KVM к интернету и откройте окно заново.");
                };
                browser.Visible = true;
                status.Visible = false;
                core.Navigate(BridgePaths.AllowedOrigin + "/");
            }
            catch (WebView2RuntimeNotFoundException)
            {
                ShowLoadError("Для окна KVM Storage нужен Microsoft Edge WebView2 Runtime. Папка KVM в Проводнике работает отдельно.");
                var install = new Button { Text = "Установить WebView2 Runtime", AutoSize = true, Anchor = AnchorStyles.Bottom | AnchorStyles.Left, Location = new Point(24, ClientSize.Height - 64) };
                install.Click += delegate { OpenWebLink("https://developer.microsoft.com/microsoft-edge/webview2/"); };
                Controls.Add(install);install.BringToFront();
            }
            catch (Exception)
            {
                ShowLoadError("Не удалось запустить окно KVM Storage. Откройте подключение Windows заново. Папка KVM в Проводнике доступна отдельно.");
            }
        }

        private void ShowLoadError(string message)
        {
            if (disposed) return;
            browser.Visible = false;status.Visible = true;status.Text = message;status.BringToFront();
        }

        private void NavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs args)
        {
            Uri uri;
            if (!Uri.TryCreate(args.Uri, UriKind.Absolute, out uri) || uri.Scheme != "https" || !String.IsNullOrEmpty(uri.UserInfo)) { args.Cancel = true;return; }
            if (!BridgePaths.IsOrigin(args.Uri) && !uri.Host.EndsWith(".cloudflareaccess.com", StringComparison.OrdinalIgnoreCase)) { args.Cancel = true;OpenWebLink(args.Uri); }
        }

        private void OpenWebLink(string address)
        {
            Uri uri;
            if (Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.Scheme == "https" && String.IsNullOrEmpty(uri.UserInfo))
                try { Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true }); } catch { }
        }

        private bool AtStorage() { return !disposed && browser.CoreWebView2 != null && BridgePaths.IsOrigin(browser.Source == null ? null : browser.Source.AbsoluteUri); }

        private void Send(object message)
        {
            if (AtStorage()) browser.CoreWebView2.PostWebMessageAsJson(json.Serialize(message));
        }

        private async void MessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs args)
        {
            if (!BridgePaths.IsOrigin(args.Source) || !AtStorage()) return;
            string requestId = null;
            try
            {
                string message = args.WebMessageAsJson;
                if (message == null || message.Length > 1024 * 1024) return;
                var data = json.DeserializeObject(message) as Dictionary<string, object>;
                if (data == null || !data.ContainsKey("protocol") || Convert.ToInt32(data["protocol"]) != 1) return;
                string type = TextField(data, "type");
                if (type == "portable-kvm.hello")
                {
                    mounted = await MountReady();
                    Send(new { type = "portable-kvm.capabilities", protocol = 1, version = "r7", copyDragOut = mounted });
                    return;
                }
                if (type != "portable-kvm.drag") return;
                requestId = TextField(data, "requestId");
                Guid parsed;
                if (!Guid.TryParse(requestId, out parsed)) return;
                if (!mounted) throw new ArgumentException("Сетевой диск KVM не подключён. Откройте подключение Windows заново.");
                if (dragging) throw new ArgumentException("Дождитесь завершения перетаскивания.");
                object entriesValue;
                if (!data.TryGetValue("entries", out entriesValue)) throw new ArgumentException("Не выбраны файлы.");
                var entries = entriesValue as object[];
                if (entries == null || entries.Length == 0 || entries.Length > 1000) throw new ArgumentException("Выберите от 1 до 1000 файлов или папок.");
                var paths = new List<string>();
                foreach (object value in entries)
                {
                    var item = value as Dictionary<string, object>;
                    string kind = TextField(item, "type");
                    if (kind != "file" && kind != "directory") throw new ArgumentException("Неизвестный тип выбранного объекта.");
                    paths.Add(BridgePaths.Resolve(mountRoot, TextField(item, "volume"), TextField(item, "namespace_path"), TextField(item, "path")));
                }
                string id = requestId;
                // Linux sources can differ only by case; let Explorer surface any
                // destination collision instead of silently omitting one source.
                string[] files = paths.Distinct(StringComparer.Ordinal).ToArray();
                // Run after dragstart has been cancelled by JS. Never fabricate mouse input.
                BeginInvoke(new Action(() => StartNativeDrag(id, files)));
            }
            catch (ArgumentException error) { if (requestId != null) DragResult(requestId, false, error.Message); }
            catch (Exception) { if (requestId != null) DragResult(requestId, false, "Не удалось начать перетаскивание. Попробуйте ещё раз или скопируйте через папку KVM в Проводнике."); }
        }

        private async Task<bool> MountReady()
        {
            // A disconnected network drive can keep Directory.Exists pending
            // longer than a browser message. Keep one bounded reply path and at
            // most one in-flight filesystem probe; later hello messages reuse
            // it until Windows resolves the old request.
            if (mountProbe == null || (mountProbe.IsCompleted && mountProbeConsumed))
            {
                mountProbeConsumed = false;
                mountProbe = Task.Run(() =>
                {
                    try { return Directory.Exists(Path.Combine(mountRoot, "Portable KVM")); }
                    catch { return false; }
                });
            }
            Task<bool> pending = mountProbe;
            Task completed = await Task.WhenAny(pending, Task.Delay(2500));
            if (completed != pending) return false;
            if (pending == mountProbe) mountProbeConsumed = true;
            return await pending;
        }

        private void StartNativeDrag(string requestId, string[] paths)
        {
            if (!AtStorage()) return;
            if (dragging || (GetAsyncKeyState(1) & 0x8000) == 0 || GetForegroundWindow() != Handle)
            {
                DragResult(requestId, false, "Перетаскивание не началось. Удерживайте левую кнопку мыши и потяните выбранные файлы ещё раз.");return;
            }
            dragging = true;
            try
            {
                var data = new DataObject();
                data.SetData(DataFormats.FileDrop, true, paths);
                using (var preference = new MemoryStream(BitConverter.GetBytes((int)DragDropEffects.Copy)))
                {
                    data.SetData("Preferred DropEffect", preference);
                    // COPY is the only allowed effect, including when Shift is held.
                    DragDropEffects result = DoDragDrop(data, DragDropEffects.Copy);
                    // Shell acceptance does not prove that the asynchronous copy has finished.
                    DragResult(requestId, result == DragDropEffects.Copy, null);
                }
            }
            catch (Exception) { DragResult(requestId, false, "Не удалось передать файлы Проводнику. Проверьте, что сетевой диск KVM подключён."); }
            finally { dragging = false; }
        }

        private void DragResult(string requestId, bool accepted, string error) { Send(new { type = "portable-kvm.drag-result", protocol = 1, requestId = requestId, accepted = accepted, error = error }); }
        private static string TextField(Dictionary<string, object> data, string key)
        {
            object value;
            if (data == null || !data.TryGetValue(key, out value) || !(value is string)) throw new ArgumentException("Неполные параметры выбранного объекта.");
            return (string)value;
        }
    }
}
