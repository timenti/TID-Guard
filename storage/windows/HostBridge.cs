// Portable KVM USB host bridge. .NET Framework 4.8, C# 5; no SMB or HTTP.sys.
using System;
using System.Collections;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using Microsoft.Win32.SafeHandles;

namespace PortableKVM {
    sealed class BridgeError : Exception {
        public readonly string Code;
        public BridgeError(string code, string message) : base(message) { Code = code; }
    }
    static class J {
        public static JavaScriptSerializer Serializer() { return new JavaScriptSerializer { MaxJsonLength = 67108864, RecursionLimit = 100 }; }
        public static Dictionary<string, object> Map(object value) {
            Dictionary<string, object> result = value as Dictionary<string, object>;
            if (result == null) throw new BridgeError("invalid_request", "Expected a JSON object.");
            return result;
        }
        public static object Get(Dictionary<string, object> value, string name, object fallback = null) { object result; return value != null && value.TryGetValue(name, out result) ? result : fallback; }
        public static string Str(Dictionary<string, object> value, string name, string fallback = "") { object result = Get(value, name); return result == null ? fallback : Convert.ToString(result, CultureInfo.InvariantCulture); }
        public static long Num(Dictionary<string, object> value, string name, long fallback = 0) { object result = Get(value, name); try { return result == null ? fallback : Convert.ToInt64(result, CultureInfo.InvariantCulture); } catch { throw new BridgeError("invalid_request", "Invalid number: " + name); } }
        public static bool Bool(Dictionary<string, object> value, string name, bool fallback = false) { object result = Get(value, name); return result == null ? fallback : Convert.ToBoolean(result, CultureInfo.InvariantCulture); }
        public static object[] Arr(object value) { if (value == null) return new object[0]; IEnumerable list = value as IEnumerable; if (list == null || value is string || value is IDictionary) throw new BridgeError("invalid_request", "Expected an array."); return list.Cast<object>().ToArray(); }
        public static Dictionary<string, object> Obj(params object[] pairs) { Dictionary<string, object> d = new Dictionary<string, object>(); for (int i = 0; i < pairs.Length; i += 2) d[(string)pairs[i]] = pairs[i + 1]; return d; }
        public static string Json(object value) { return Serializer().Serialize(value); }
        public static string Hex(byte[] value) { return BitConverter.ToString(value).Replace("-", "").ToLowerInvariant(); }
        public static string Hash(string value) { using (SHA256 h = SHA256.Create()) return Hex(h.ComputeHash(Encoding.UTF8.GetBytes(value))); }
        public static string Id() { return Guid.NewGuid().ToString("N"); }
        public static bool Equal(string a, string b) { byte[] x = Encoding.UTF8.GetBytes(a ?? ""), y = Encoding.UTF8.GetBytes(b ?? ""); int diff = x.Length ^ y.Length; int n = Math.Max(x.Length, y.Length); for (int i = 0; i < n; i++) diff |= (i < x.Length ? x[i] : 0) ^ (i < y.Length ? y[i] : 0); return diff == 0; }
        public static void Atomic(string path, object value, bool createOnly = false) {
            // Same volume, short independent name, no nested GUID suffix on long bindings.
            byte[] data = Encoding.UTF8.GetBytes(Json(value));
            string temp = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(path)), ".new-" + Id());
            bool owned = false;
            try {
                using (FileStream f = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 65536, FileOptions.WriteThrough)) {
                    owned = true;
                    f.Write(data, 0, data.Length);
                    f.Flush(true);
                }
                if (createOnly) {
                    try { File.Move(temp, path); }
                    catch (IOException) { if (!File.Exists(path)) throw; }
                } else if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            } finally { if (owned && File.Exists(temp)) File.Delete(temp); }
        }
        public static T Read<T>(string path) { return Serializer().Deserialize<T>(File.ReadAllText(path, Encoding.UTF8)); }
        public static void PrivateDirectory(string path) {
            if (!Directory.Exists(path)) Directory.CreateDirectory(path);
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) throw new BridgeError("unsafe_path", "Private storage cannot be a reparse point.");
            DirectorySecurity acl = new DirectorySecurity(); SecurityIdentifier user = WindowsIdentity.GetCurrent().User;
            acl.SetOwner(user); acl.SetAccessRuleProtection(true, false);
            foreach (SecurityIdentifier sid in new[] { user, new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null) })
                acl.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
            Directory.SetAccessControl(path, acl);
        }
    }
    static class Native {
        [StructLayout(LayoutKind.Sequential)] public struct Info {
            public uint Attributes; public System.Runtime.InteropServices.ComTypes.FILETIME Creation, Access, Write;
            public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
        }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetFileInformationByHandle(SafeFileHandle h, out Info info);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetFileInformationByHandle(SafeFileHandle h, int kind, IntPtr value, uint length);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool GetVolumeInformation(string root, StringBuilder label, int labelSize, out uint serial, out uint maximum, out uint flags, StringBuilder filesystem, int filesystemSize);
        public static string LongPath(string path) { return path.StartsWith("\\\\?\\", StringComparison.Ordinal) ? path : "\\\\?\\" + path; }
        public static SafeFileHandle Open(string path, bool data = false) {
            SafeFileHandle h = CreateFile(LongPath(path), data ? 0x80000000u : 0x80u, data ? 1u : 3u, IntPtr.Zero, 3, 0x02200000u, IntPtr.Zero);
            if (h.IsInvalid) { int error = Marshal.GetLastWin32Error(); h.Dispose(); Win32Exception exception = new Win32Exception(error); exception.Data["native_path"] = path; exception.Data["native_operation"] = "CreateFile"; throw exception; }
            Info info = Stat(h);
            if ((info.Attributes & 0x400) != 0) { h.Dispose(); throw new BridgeError("unsafe_path", "Links and junctions are not exported."); }
            return h;
        }
        static SafeFileHandle OpenChange(string path) {
            SafeFileHandle h = CreateFile(LongPath(path), 0x10080u, 1u, IntPtr.Zero, 3, 0x02200000u, IntPtr.Zero);
            if (h.IsInvalid) { int error = Marshal.GetLastWin32Error(); h.Dispose(); Win32Exception exception = new Win32Exception(error); exception.Data["native_path"] = path; exception.Data["native_operation"] = "CreateFile DELETE"; throw exception; }
            if ((Stat(h).Attributes & 0x400) != 0) { h.Dispose(); throw new BridgeError("unsafe_path", "Links and junctions are not exported."); }
            return h;
        }
        public static Info MoveExact(string source, string destination, string expected, bool singleLink = false) {
            using (SafeFileHandle h = OpenChange(source)) {
                Info original = Stat(h);
                if (!J.Equal(Fingerprint(original), expected)) throw new BridgeError("file_changed", "Source changed before the operation.");
                if (singleLink && (IsDirectory(original) || original.Links != 1)) throw new BridgeError("precondition_failed", "Replacing a file with additional hard links is not supported. Save under a new name.");
                byte[] name = Encoding.Unicode.GetBytes(destination); int rootOffset = IntPtr.Size == 8 ? 8 : 4, lengthOffset = rootOffset + IntPtr.Size, nameOffset = lengthOffset + 4;
                // Win32's absolute DOS-path conversion may inspect the terminator
                // even though FileNameLength excludes it. Never expose heap tail.
                int bufferSize = nameOffset + name.Length + 2;
                IntPtr value = Marshal.AllocHGlobal(bufferSize);
                try { for (int i = 0; i < bufferSize; i++) Marshal.WriteByte(value, i, 0); Marshal.WriteIntPtr(value, rootOffset, IntPtr.Zero); Marshal.WriteInt32(value, lengthOffset, name.Length); Marshal.Copy(name, 0, IntPtr.Add(value, nameOffset), name.Length); if (!SetFileInformationByHandle(h, 3, value, (uint)bufferSize)) throw new Win32Exception(Marshal.GetLastWin32Error()); }
                finally { Marshal.FreeHGlobal(value); }
                // Bind a publication receipt to this exact rename handle;
                // another writer may occupy the path after we close it.
                return Stat(h);
            }
        }
        public static void DeletePrivate(string path) {
            using (SafeFileHandle h = OpenChange(path)) {
                if (IsDirectory(Stat(h))) throw new BridgeError("unsafe_path", "Expected a private staging file.");
                IntPtr value = Marshal.AllocHGlobal(1);
                try { Marshal.WriteByte(value, 1); if (!SetFileInformationByHandle(h, 4, value, 1)) throw new Win32Exception(Marshal.GetLastWin32Error()); }
                finally { Marshal.FreeHGlobal(value); }
            }
        }
        public static Info Stat(SafeFileHandle h) { Info info; if (!GetFileInformationByHandle(h, out info)) throw new Win32Exception(Marshal.GetLastWin32Error()); return info; }
        public static long Ticks(System.Runtime.InteropServices.ComTypes.FILETIME time) { return ((long)(uint)time.dwHighDateTime << 32) | (uint)time.dwLowDateTime; }
        public static long Size(Info i) { return ((long)i.SizeHigh << 32) | i.SizeLow; }
        public static bool IsDirectory(Info i) { return (i.Attributes & 0x10) != 0; }
        public static string Token(Info i) { return i.Volume.ToString("x8") + ":" + i.IndexHigh.ToString("x8") + i.IndexLow.ToString("x8") + ":" + Ticks(i.Creation); }
        public static string Fingerprint(Info i) { return Token(i) + (IsDirectory(i) ? ":d" : ":f:" + Size(i) + ":" + Ticks(i.Write)); }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetVolumeNameForVolumeMountPoint(string root, StringBuilder name, int capacity);
        public static string VolumeName(string root) {
            StringBuilder name = new StringBuilder(128);
            if (!GetVolumeNameForVolumeMountPoint(root, name, name.Capacity)) throw new Win32Exception(Marshal.GetLastWin32Error());
            return name.ToString().ToUpperInvariant();
        }
        public static string Serial(string root) { uint serial, maximum, flags; if (!GetVolumeInformation(root, null, 0, out serial, out maximum, out flags, null, 0)) throw new Win32Exception(Marshal.GetLastWin32Error()); return serial.ToString("X8"); }
        public static double Time(Info i) { return (DateTime.FromFileTimeUtc(Ticks(i.Write)) - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds; }
    }
    sealed class Entry {
        public string id, path, location, type, identity, token, revision, sha, etag;
        public string content_type;
        public Dictionary<string, string> metadata = new Dictionary<string, string>();
        public long size; public double mtime; public bool deleted;
        // Legacy indexes can supply this flag during deserialization.
        public bool purged = false;
    }
    sealed class Part {
        public int number; public string path, md5, sha; public long size; public double mtime;
    }
    sealed class Upload {
        public string id, actor, request_id, name, sha, state, error_code, error_message, stage, stage_identity, result_id, content_type;
        public long size, offset, assembly_offset; public bool multipart;
        public Dictionary<string, string> metadata = new Dictionary<string, string>();
        public Dictionary<string, Part> parts = new Dictionary<string, Part>();
        public List<int> selection = new List<int>(); public int assembled;
        public string etag;
        public Dictionary<string, object> result;
        public bool destination_frozen, completion_frozen, replace;
        public string disk_serial, created_generation, previous_path;
        public Entry previous;
        [ScriptIgnore] public readonly object Gate = new object();
        [ScriptIgnore] public volatile bool Working;
    }
    sealed class ActionStep {
        public string id, source, target, stage, fingerprint, published_fingerprint, kind, state;
    }
    sealed class ActionRecord {
        public string id, request, action; public List<ActionStep> steps = new List<ActionStep>(); public bool completed;
        [ScriptIgnore] public readonly object Gate = new object();
    }
    sealed class Guard : IDisposable {
        readonly List<SafeFileHandle> handles = new List<SafeFileHandle>();
        public readonly string Full; public Native.Info? Final;
        public Guard(Disk disk, string path, bool missingLeaf = false, bool createParents = false, bool internalPath = false) {
            disk.Check(); string relative = disk.Clean(path, true, internalPath); Full = disk.Absolute(relative);
            try {
                string current = disk.Root; SafeFileHandle root = Native.Open(current); handles.Add(root);
                string[] components = relative.Length == 0 ? new string[0] : relative.Split('/');
                if (components.Length == 0) { Final = Native.Stat(root); return; }
                for (int i = 0; i < components.Length; i++) {
                    current = Path.Combine(current, components[i]); bool last = i == components.Length - 1;
                    try {
                        SafeFileHandle h = Native.Open(current); handles.Add(h); Native.Info info = Native.Stat(h);
                        if (!last && !Native.IsDirectory(info)) throw new BridgeError("invalid_path", "A parent is not a directory.");
                        if (last) Final = info;
                    } catch (Win32Exception error) {
                        if (error.NativeErrorCode != 2 && error.NativeErrorCode != 3) throw;
                        if (last && missingLeaf) { Final = null; return; }
                        if (!last && createParents) {
                            Directory.CreateDirectory(current); SafeFileHandle h = Native.Open(current); handles.Add(h);
                            if (!Native.IsDirectory(Native.Stat(h))) throw new BridgeError("unsafe_path", "Invalid parent directory.");
                        } else throw;
                    }
                }
            } catch { Dispose(); throw; }
        }
        public void Dispose() { for (int i = handles.Count - 1; i >= 0; i--) handles[i].Dispose(); handles.Clear(); }
    }
    sealed class Disk {
        public readonly string Id, Label, DisplayLabel, Root, Serial, Generation, StateDir, Workspace;
        public readonly bool Writable; readonly List<string> excludes;
        readonly object indexGate = new object();
        readonly Dictionary<string, Entry> entries = new Dictionary<string, Entry>();
        readonly Dictionary<string, Upload> uploads = new Dictionary<string, Upload>();
        readonly Dictionary<string, ActionRecord> actions = new Dictionary<string, ActionRecord>();
        const long Reserve = 67108864;
        public bool BackgroundBusy() {
            Upload[] snapshot; lock (indexGate) snapshot = uploads.Values.ToArray();
            foreach (Upload upload in snapshot) if (upload.Working) return true;
            return false;
        }
        public void RecoverPending() {
            Upload[] snapshot; lock (indexGate) snapshot = uploads.Values.Where(u => u.destination_frozen && (u.state == "verifying" || u.state == "publishing")).ToArray();
            foreach (Upload u in snapshot) lock (u.Gate) {
                try { Check(true); QueueComplete(u); }
                catch { u.error_code = "operation_pending"; u.error_message = "Saved publication is awaiting the original disk. Its data was retained."; try { Save(u); } catch { } }
            }
        }
        readonly string legacyBinding;
        // A legacy profile can be shared by multiple PCs. Keep one local random
        // binding per approved root. Never derive a grant from the letter alone.
        static string Binding(string path, Func<string> create, string pattern) {
            if (!File.Exists(path)) {
                J.Atomic(path, create(), true);
            }
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new BridgeError("unsafe_state", "Invalid binding file.");
            string saved = J.Read<string>(path);
            if (!Regex.IsMatch(saved ?? "", pattern)) throw new BridgeError("unsafe_state", "Invalid disk binding.");
            return saved;
        }
        string pinnedVolume;
        void VerifyVolume() {
            if (legacyBinding == null) return;
            string actual = J.Hash(Native.VolumeName(Root));
            lock (indexGate) {
                if (pinnedVolume == null)
                    pinnedVolume = Binding(legacyBinding, () => actual, @"\A[a-f0-9]{64}\z");
                if (!J.Equal(pinnedVolume, actual))
                    throw new BridgeError("volume_changed", "This volume no longer matches the original Windows disk.");
            }
        }
        public Disk(Dictionary<string, object> config, Dictionary<string, object> root, string boot) {
            Id = J.Str(root, "id"); Label = J.Str(root, "label"); DisplayLabel = J.Str(root, "display_label", Label);
            Root = J.Str(root, "path"); Serial = J.Str(root, "volumeSerial").Replace("-", "").ToUpperInvariant();
            if (!Regex.IsMatch(Id, "^[a-z0-9_-]{1,32}$") || !Regex.IsMatch(Root, "^[A-Za-z]:\\\\$") || !Regex.IsMatch(Serial, "^[0-9A-F]{8}$")) throw new BridgeError("unsafe_config", "Invalid approved Windows root.");
            Writable = J.Bool(root, "writable"); Workspace = ".portable-kvm-" + J.Hash(J.Str(config, "host_id")).Substring(0, 20);
            // Keep the original local directory so upload recovery and indexes survive the upgrade.
            StateDir = Path.Combine(J.Str(config, "state_directory"), Id); J.PrivateDirectory(StateDir);
            if (!Regex.IsMatch(Id, @"\Av2[a-f0-9]{24}\z")) {
                string scope = J.Hash(J.Str(config, "host_id") + "|" + Id + "|" + Serial);
                string seed = Binding(Path.Combine(StateDir, "binding-" + scope + ".json"), J.Id, @"\A[a-f0-9]{32}\z");
                Id = "v2" + J.Hash(scope + "|" + seed).Substring(0, 24);
                legacyBinding = Path.Combine(StateDir, "volume-" + Id + ".json");
            }
            // In-flight requests must still fail closed after every restart.
            Generation = J.Hash(J.Str(config, "host_id") + "|" + Id + "|" + Serial + "|" + boot).Substring(0, 32);
            excludes = J.Arr(J.Get(config, "exclude_paths")).Select(x => Path.GetFullPath(Convert.ToString(x)).TrimEnd('\\')).ToList();
            string index = Path.Combine(StateDir, "entries.json");
            if (File.Exists(index)) { foreach (Entry e in J.Read<List<Entry>>(index)) entries[e.id] = e; }
            foreach (string file in Directory.GetFiles(StateDir, "upload-*.json")) { Upload u = J.Read<Upload>(file); if (!Regex.IsMatch(u.id ?? "", "^[a-f0-9]{32}$")) throw new BridgeError("unsafe_state", "Invalid saved upload."); uploads[u.id] = u; }
            foreach (string file in Directory.GetFiles(StateDir, "action-*.json")) { ActionRecord a = J.Read<ActionRecord>(file); actions[a.id] = a; }
        }
        public void Check(bool write = false) {
            DriveInfo info = new DriveInfo(Root);
            if (!info.IsReady || (info.DriveType != DriveType.Fixed && info.DriveType != DriveType.Removable)) throw new BridgeError("volume_unavailable", "Windows disk is not available.");
            if (!String.Equals(Native.Serial(Root), Serial, StringComparison.OrdinalIgnoreCase)) throw new BridgeError("volume_changed", "A different Windows disk uses this drive letter. Reconfigure the connection.");
            VerifyVolume();
            if (write && !Writable) throw new BridgeError("volume_read_only", "This disk is shared read-only.");
        }
        public string Clean(string path, bool root = false, bool internalPath = false) {
            if (path == null || path.Length > 24000 || path.IndexOf('\\') >= 0 || path.StartsWith("/", StringComparison.Ordinal) || path.EndsWith("/", StringComparison.Ordinal)) throw new BridgeError("invalid_path", "Invalid Windows path.");
            if (path.Length == 0) { if (root) return path; throw new BridgeError("invalid_path", "A file or folder name is required."); }
            foreach (string piece in path.Split('/')) {
                if (piece.Length == 0 || piece.Length > 255 || piece == "." || piece == ".." || piece.EndsWith(".", StringComparison.Ordinal) || piece.EndsWith(" ", StringComparison.Ordinal) || Regex.IsMatch(piece, "[<>:\"|?*\\x00-\\x1f]") || Regex.IsMatch(piece, "^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\\..*)?$", RegexOptions.IgnoreCase)) throw new BridgeError("invalid_path", "This name is not supported by Windows.");
                if (!internalPath && piece.StartsWith(".portable-kvm-", StringComparison.OrdinalIgnoreCase)) throw new BridgeError("access_denied", "Private transfer storage is not exported.");
            }
            string full = Absolute(path).TrimEnd('\\');
            foreach (string excluded in excludes) if (full.Equals(excluded, StringComparison.OrdinalIgnoreCase) || full.StartsWith(excluded + "\\", StringComparison.OrdinalIgnoreCase)) throw new BridgeError("access_denied", "Connector credentials and caches are not exported.");
            new UTF8Encoding(false, true).GetBytes(path);
            return path;
        }
        public string Absolute(string relative) { return Path.Combine(Root, relative.Replace('/', '\\')); }
        static string Parent(string path) { int slash = path.LastIndexOf('/'); return slash < 0 ? "" : path.Substring(0, slash); }
        static string Name(string path) { int slash = path.LastIndexOf('/'); return path.Substring(slash + 1); }
        static string Join(string parent, string leaf) { return parent.Length == 0 ? leaf : parent + "/" + leaf; }
        void SaveIndex() { J.Atomic(Path.Combine(StateDir, "entries.json"), entries.Values.ToArray()); }
        void Save(Upload u) { J.Atomic(Path.Combine(StateDir, "upload-" + u.id + ".json"), u); }
        void Save(ActionRecord a) { J.Atomic(Path.Combine(StateDir, "action-" + J.Hash(a.id).Substring(0, 32) + ".json"), a); }
        Entry Register(string path, Native.Info info, string sha = null, string etag = null) {
            string identity = Native.Fingerprint(info), id = J.Hash(Serial + "|" + path.ToUpperInvariant() + "|" + identity).Substring(0, 32);
            lock (indexGate) {
                Entry prior;
                if (entries.TryGetValue(id, out prior) && !prior.deleted && !prior.purged) { if (sha != null) prior.sha = sha; if (etag != null) prior.etag = etag; return prior; }
                Entry e = new Entry { id = id, path = path, location = path, identity = identity, token = Native.Token(info), revision = J.Hash(Serial + "|" + path + "|" + identity), type = Native.IsDirectory(info) ? "directory" : "file", size = Native.IsDirectory(info) ? 0 : Native.Size(info), mtime = Native.Time(info), sha = sha, etag = etag };
                entries[id] = e; return e;
            }
        }
        Entry GetEntry(string id, bool deleted = false) {
            lock (indexGate) {
                Entry e; if (!entries.TryGetValue(id ?? "", out e) || e.purged || (e.deleted && !deleted)) throw new BridgeError("unavailable", "This entry is no longer available. Refresh the folder."); return e;
            }
        }
        Guard Verify(Entry e) {
            Guard guard = new Guard(this, e.location, false, false, e.deleted);
            if (!guard.Final.HasValue || Native.Fingerprint(guard.Final.Value) != e.identity) { guard.Dispose(); throw new BridgeError("file_changed", "The Windows file changed. Refresh the folder."); }
            return guard;
        }
        Dictionary<string, object> Public(Entry e) { Dictionary<string, object> result = J.Obj("id", e.id, "path", e.path, "name", Name(e.path), "type", e.type, "size", e.size, "mtime", e.mtime, "etag", e.etag ?? e.revision, "content_type", e.content_type ?? "application/octet-stream"); if (!String.IsNullOrEmpty(e.sha)) result["sha"] = e.sha; return result; }
        Dictionary<string, object> EntryInfo(Entry e) { return J.Obj("id", e.id, "name", e.path, "path", e.path, "type", e.type, "size", e.size, "sha256", e.sha, "sha", e.sha, "revision", e.revision, "etag", e.etag ?? e.revision, "mtime", e.mtime, "content_type", e.content_type ?? "application/octet-stream", "metadata", e.metadata ?? new Dictionary<string, string>()); }
        object ObjectInfo(Entry e) { using (Guard g = Verify(e)) { return EntryInfo(e); } }
        public object Capacity() {
            Check(); DriveInfo d = new DriveInfo(Root); long pending;
            lock (indexGate) pending = uploads.Values.Where(u => !u.multipart && (u.state == "receiving" || u.state == "verifying")).Sum(u => Math.Max(0, u.size - u.offset));
            return J.Obj("filesystem_bytes", d.TotalSize, "free_bytes", d.AvailableFreeSpace, "reserve_bytes", Reserve, "pending_bytes", pending, "trash_bytes", 0, "available_for_new_upload_bytes", Math.Max(0, d.AvailableFreeSpace - Reserve - pending));
        }
        Dictionary<string,string> KnownFolders() {
            var result = new Dictionary<string,string>();
            string[] keys = {"desktop","downloads","documents","pictures","music","videos"};
            string[] names = {"Desktop","{374DE290-123F-4565-9164-39C4925E467B}","Personal","My Pictures","My Music","My Video"};
            try {
                using (var shell = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")) {
                    if (shell == null) return result;
                    for (int i = 0; i < names.Length; i++) {
                        string path = shell.GetValue(names[i]) as string;
                        if (String.IsNullOrEmpty(path) || !path.StartsWith(Root, StringComparison.OrdinalIgnoreCase)) continue;
                        try {
                            string full = Path.GetFullPath(path);
                            if (!full.StartsWith(Root, StringComparison.OrdinalIgnoreCase)) continue;
                            string rel = Clean(full.Substring(Root.Length).TrimEnd('\\').Replace('\\','/'));
                            using (var g = new Guard(this, rel)) {
                                if (Native.IsDirectory(g.Final.Value)) result[keys[i]] = rel;
                            }
                        } catch (Exception) { /* Optional, unavailable or outside the export. */ }
                    }
                }
            } catch (Exception) { /* A missing Windows profile must not hide a disk. */ }
            return result;
        }
        public object Descriptor() {
            bool available = false; string reason = ""; object capacity = null;
            try { Check(); capacity = Capacity(); available = true; } catch (Exception ex) { reason = ex is BridgeError ? ex.Message : "The approved Windows disk is unavailable."; }
            return J.Obj("id", Id, "computer", Environment.MachineName, "folders", available ? KnownFolders() : null, "label", Label, "display_label", DisplayLabel, "generation", Generation, "available", available, "writable", available && Writable, "reason", reason, "capacity", capacity, "capabilities", J.Obj("preview", true, "download", true, "upload", Writable, "replace", Writable, "mkdir", Writable, "rename", Writable, "copy", Writable, "move", Writable, "trash", Writable, "restore", Writable, "purge", false, "share", false, "cross_volume", false));
        }
        object Explorer(Dictionary<string, object> a) {
            Check(); string path = Clean(J.Str(a, "path"), true); bool deleted = J.Bool(a, "deleted"); int offset = (int)J.Num(a, "offset"), limit = (int)J.Num(a, "limit", 200);
            if (offset < 0 || limit < 1 || limit > 1000) throw new BridgeError("invalid_page", "Invalid listing page.");
            string search = J.Str(a, "search"), sort = J.Str(a, "sort", "name"), order = J.Str(a, "order", "asc"); List<Entry> rows = new List<Entry>();
            if (deleted) {
                lock (indexGate) { foreach (Entry e in entries.Values.Where(x => x.deleted && !x.purged)) { try { using (Guard g = Verify(e)) rows.Add(e); } catch { } } }
            } else using (Guard directory = new Guard(this, path)) {
                if (!Native.IsDirectory(directory.Final.Value)) throw new BridgeError("invalid_path", "Not a directory.");
                int count = 0;
                foreach (string full in Directory.EnumerateFileSystemEntries(directory.Full)) {
                    if (++count > 50000) throw new BridgeError("volume_listing_limit", "This folder is too large to list at once.");
                    string child = Join(path, Path.GetFileName(full));
                    try { using (Guard g = new Guard(this, child)) rows.Add(Register(child, g.Final.Value)); }
                    catch (BridgeError ex) { if (ex.Code != "access_denied" && ex.Code != "unsafe_path" && ex.Code != "invalid_path") throw; }
                    catch (UnauthorizedAccessException) { }
                    catch (Win32Exception ex) { if (ex.NativeErrorCode != 2 && ex.NativeErrorCode != 3 && ex.NativeErrorCode != 5 && ex.NativeErrorCode != 32) throw; }
                }
                lock (indexGate) SaveIndex();
            }
            rows = rows.Where(x => Name(x.path).IndexOf(search, StringComparison.OrdinalIgnoreCase) >= 0).ToList();
            rows.Sort(delegate(Entry x, Entry y) {
                if (!deleted && x.type != y.type) return x.type == "directory" ? -1 : 1;
                int n = sort == "size" ? x.size.CompareTo(y.size) : sort == "mtime" ? x.mtime.CompareTo(y.mtime) : sort == "type" ? StringComparer.OrdinalIgnoreCase.Compare(Path.GetExtension(x.path), Path.GetExtension(y.path)) : StringComparer.OrdinalIgnoreCase.Compare(Name(x.path), Name(y.path));
                if (n == 0) n = StringComparer.OrdinalIgnoreCase.Compare(x.path, y.path); return order == "desc" ? -n : n;
            });
            return J.Obj("entries", rows.Skip(offset).Take(limit).Select(Public).ToArray(), "path", path, "total", rows.Count, "offset", offset);
        }
        object Mkdir(string path) {
            Check(true); Clean(path);
            using (Guard g = new Guard(this, path, true, true)) {
                if (g.Final.HasValue) { if (!Native.IsDirectory(g.Final.Value)) throw new BridgeError("name_exists", "A file already uses this name."); }
                else Directory.CreateDirectory(g.Full);
            }
            using (Guard g = new Guard(this, path)) { Entry e = Register(path, g.Final.Value); lock (indexGate) SaveIndex(); return Public(e); }
        }
        // A temporary folder must be private from its first instant. Do not
        // request WRITE_OWNER on user volumes. A normal creator can secure
        // its own directory even where Windows denies ownership changes.
        static bool PrivateWorkspaceAcl(DirectorySecurity acl, SecurityIdentifier user, SecurityIdentifier system) {
            if (!acl.AreAccessRulesProtected || !user.Equals(acl.GetOwner(typeof(SecurityIdentifier)))) return false;
            bool ownerRule = false, systemRule = false;
            foreach (FileSystemAccessRule rule in acl.GetAccessRules(true, true, typeof(SecurityIdentifier))) {
                if (rule.IsInherited || rule.AccessControlType != AccessControlType.Allow ||
                    rule.FileSystemRights != FileSystemRights.FullControl || rule.PropagationFlags != PropagationFlags.None ||
                    rule.InheritanceFlags != (InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit)) return false;
                if (user.Equals(rule.IdentityReference)) ownerRule = true;
                else if (system.Equals(rule.IdentityReference)) systemRule = true;
                else return false;
            }
            return ownerRule && systemRule;
        }
        void PrepareWorkspace(string path, bool hidden) {
            string phase = "create";
            try {
                SecurityIdentifier user = WindowsIdentity.GetCurrent().User, system = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
                DirectorySecurity security = new DirectorySecurity();
                security.SetAccessRuleProtection(true, false);
                foreach (SecurityIdentifier sid in new[] { user, system })
                    security.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
                using (Guard parent = new Guard(this, path, true, false, true)) {
                    if (!parent.Final.HasValue) Directory.CreateDirectory(parent.Full, security);
                    using (Guard entry = new Guard(this, path, false, false, true)) {
                        if (!Native.IsDirectory(entry.Final.Value)) throw new BridgeError("unsafe_path", "Transfer workspace is not a directory.");
                        phase = "verify";
                        DirectorySecurity actual = Directory.GetAccessControl(entry.Full);
                        if (!user.Equals(actual.GetOwner(typeof(SecurityIdentifier))))
                            throw new BridgeError("access_denied", "Windows workspace belongs to a different account.");
                        if (!PrivateWorkspaceAcl(actual, user, system)) {
                            // Only repair a previously interrupted, empty workspace
                            // owned by this user. Never modify a foreign directory.
                            if (Directory.EnumerateFileSystemEntries(entry.Full).Any())
                                throw new BridgeError("access_denied", "Windows workspace permissions do not match.");
                            phase = "protect";
                            Directory.SetAccessControl(entry.Full, security);
                            if (!PrivateWorkspaceAcl(Directory.GetAccessControl(entry.Full), user, system))
                                throw new BridgeError("access_denied", "Windows workspace protection could not be verified.");
                        }
                        phase = "hide";
                        if (hidden && (entry.Final.Value.Attributes & (uint)FileAttributes.Hidden) == 0)
                            File.SetAttributes(entry.Full, File.GetAttributes(entry.Full) | FileAttributes.Hidden);
                    }
                }
            } catch (UnauthorizedAccessException) {
                throw new BridgeError("access_denied", "Windows denied transfer folder operation (" + phase + ").");
            }
        }
        string MakeWorkspace(string parent, string uid, string category) {
            string work = Join(parent, Workspace);
            PrepareWorkspace(work, true);
            string target = Join(work, category + "-" + uid);
            PrepareWorkspace(target, false);
            return target;
        }
        void DeletePrivate(string relative) {
            Clean(relative, false, true);
            using (Guard parent = new Guard(this, Parent(relative), false, false, true)) {
                try { Native.DeletePrivate(Absolute(relative)); }
                catch (Win32Exception error) { if (error.NativeErrorCode != 2 && error.NativeErrorCode != 3) throw; }
            }
        }
        Native.Info MoveExact(string source, string target, string expected, bool sourcePrivate = false, bool targetPrivate = false, bool singleLink = false) {
            Clean(source, false, sourcePrivate); Clean(target, false, targetPrivate);
            using (Guard sourceParent = new Guard(this, Parent(source), false, false, sourcePrivate))
            using (Guard destination = new Guard(this, target, true, false, targetPrivate)) {
                if (destination.Final.HasValue) throw new BridgeError("name_exists", "Destination already exists. It was not overwritten.");
                return Native.MoveExact(Absolute(source), destination.Full, expected, singleLink);
            }
        }
        Upload GetUpload(string uid, string actor) {
            lock (indexGate) { Upload u; if (!uploads.TryGetValue(uid ?? "", out u) || (actor != null && !J.Equal(u.actor, actor))) throw new BridgeError("unknown_upload", "This transfer is not available."); return u; }
        }
        Upload LookupUpload(Dictionary<string, object> args, bool owner = false) {
            Upload upload = GetUpload(J.Str(args, "uid"), owner ? null : J.Str(args, "actor"));
            if (J.Get(args, "key") != null && !J.Equal(upload.name, J.Str(args, "key"))) throw new BridgeError("unknown_upload", "Multipart key does not match the saved upload.");
            return upload;
        }
        object Status(Upload u) {
            Dictionary<string, object> result = J.Obj("id", u.id, "name", u.name, "size", u.size, "sha", u.sha, "offset", u.offset, "state", u.state == "publishing" ? "verifying" : u.state, "error_code", u.error_code, "error_message", u.error_message, "working", u.Working);
            result["destination"] = Destination(u);
            if (u.multipart) { result["parts"] = Parts(u); result["etag"] = u.etag; }
            if (u.state == "committed" && u.result_id != null) result["result"] = u.result ?? EntryInfo(GetEntry(u.result_id, true));
            return result;
        }
        static object[] Parts(Upload u) { return u.parts.Values.OrderBy(p => p.number).Select(p => (object)J.Obj("number", p.number, "etag", p.md5, "md5", p.md5, "sha", p.sha, "sha256", p.sha, "size", p.size, "mtime", p.mtime)).ToArray(); }
        static Dictionary<string, object> Destination(Upload u) { return u.previous == null ? J.Obj("exists", false) : J.Obj("exists", true, "id", u.previous.id, "revision", u.previous.revision); }
        static bool SameDestination(Dictionary<string, object> a, Dictionary<string, object> b) {
            return J.Bool(a, "exists") == J.Bool(b, "exists") && J.Equal(J.Str(a, "id"), J.Str(b, "id")) && J.Equal(J.Str(a, "revision"), J.Str(b, "revision"));
        }
        Upload Begin(Dictionary<string, object> a, bool multipart) {
            Check(true); string actor = J.Str(a, "actor"), request = J.Str(a, "request_id", J.Id()), name = Clean(J.Str(a, multipart ? "key" : "path")); long size = J.Num(a, "size"); string sha = J.Str(a, "sha256");
            string replaceId = multipart ? "" : J.Str(a, "replace_id");
            if (actor.Length == 0 || actor.Length > 256 || request.Length == 0 || request.Length > 128 || size < 0 || (!multipart && !Regex.IsMatch(sha, "^[a-f0-9]{64}$"))) throw new BridgeError("invalid_manifest", "Invalid transfer manifest.");
            lock (indexGate) {
                if (!multipart) {
                    Upload prior = uploads.Values.FirstOrDefault(u => u.actor == actor && u.request_id == request && !u.multipart);
                    if (prior != null) {
                        if (prior.name != name || prior.size != size || prior.sha != sha || replaceId != (prior.previous == null ? "" : prior.previous.id)) throw new BridgeError("idempotency_conflict", "Transfer identifier already used for a different file.");
                        if (prior.state == "receiving" && prior.offset == 0) using (Guard g = new Guard(this, prior.stage, true, false, true)) if (!g.Final.HasValue) using (FileStream f = new FileStream(g.Full, FileMode.CreateNew, FileAccess.Write, FileShare.None)) f.Flush(true);
                        return prior;
                    }
                }
                if (uploads.Values.Any(u => u.name.Equals(name, StringComparison.OrdinalIgnoreCase) && u.state != "committed" && u.state != "cancelled" && u.state != "failed")) throw new BridgeError("name_exists", "A transfer to this name is already in progress.");
                bool frozen = multipart && J.Get(a, "destination") != null; Entry previous = null;
                Dictionary<string, object> expected = frozen ? J.Map(J.Get(a, "destination")) : J.Obj("exists", false);
                using (Guard destination = new Guard(this, name, true, true)) {
                    // For a browser upload the listing id already binds the name,
                    // volume and native file fingerprint. Pin its revision as for S3.
                    if (replaceId.Length > 0) {
                        if (!destination.Final.HasValue || Native.IsDirectory(destination.Final.Value))
                            throw new BridgeError("precondition_failed", "Destination changed. Refresh the folder.");
                        Entry visible = Register(name, destination.Final.Value);
                        if (visible.id != replaceId) throw new BridgeError("precondition_failed", "File changed. Refresh the folder.");
                        expected = J.Obj("exists", true, "id", visible.id, "revision", visible.revision);
                        frozen = true;
                    }
                    if (J.Bool(expected, "exists")) {
                        if (!destination.Final.HasValue || Native.IsDirectory(destination.Final.Value)) throw new BridgeError("precondition_failed", "The destination file changed before this upload began.");
                        if (destination.Final.Value.Links != 1) throw new BridgeError("precondition_failed", "Replacing a file with additional hard links is not supported. Save under a new name.");
                        previous = Register(name, destination.Final.Value);
                        if (!SameDestination(expected, J.Obj("exists", true, "id", previous.id, "revision", previous.revision))) throw new BridgeError("precondition_failed", "The destination revision changed before this upload began.");
                        previous = J.Serializer().Deserialize<Entry>(J.Json(previous));
                    } else if (destination.Final.HasValue) throw new BridgeError("name_exists", "Destination already exists. Existing files are preserved.");
                    else if (J.Str(expected, "id").Length != 0 || J.Str(expected, "revision").Length != 0) throw new BridgeError("invalid_manifest", "An absent destination cannot have a revision.");
                }
                if (!multipart && size > Convert.ToInt64(J.Map(Capacity())["available_for_new_upload_bytes"])) throw new BridgeError("insufficient_space", "Not enough free space on the Windows disk.");
                string uid = J.Id(), workspace = MakeWorkspace(Parent(name), uid, "upload");
                Upload upload = new Upload { id = uid, actor = actor, request_id = request, name = name, sha = multipart ? null : sha, size = size, state = "receiving", error_code = "", error_message = "", multipart = multipart, stage = Join(workspace, "payload"), content_type = J.Str(a, "ct", "application/octet-stream"), destination_frozen = frozen, replace = replaceId.Length > 0, previous = previous, previous_path = previous == null ? null : Join(workspace, "previous"), disk_serial = Serial, created_generation = Generation };
                if (J.Get(a, "metadata") != null) foreach (KeyValuePair<string, object> pair in J.Map(J.Get(a, "metadata"))) upload.metadata[pair.Key] = Convert.ToString(pair.Value);
                Save(upload); uploads[uid] = upload;
                using (Guard guard = new Guard(this, upload.stage, true, false, true)) using (FileStream file = new FileStream(guard.Full, FileMode.CreateNew, FileAccess.Write, FileShare.None)) file.Flush(true);
                return upload;
            }
        }
        public object Append(Dictionary<string, object> q, byte[] bytes) {
            Check(true); Upload u = GetUpload(J.Str(q, "uid"), J.Str(q, "actor")); long offset = J.Num(q, "offset");
            lock (u.Gate) {
                if (u.multipart || u.state != "receiving") throw new BridgeError("upload_state", "This transfer is not receiving data.");
                if (offset < 0 || offset > u.offset || bytes.Length > 8388608 || offset + bytes.Length > u.size) throw new BridgeError("invalid_offset", "Invalid transfer offset.");
                using (Guard g = new Guard(this, u.stage, false, false, true)) using (FileStream file = new FileStream(g.Full, FileMode.Open, FileAccess.ReadWrite, FileShare.Read)) {
                    if (offset < u.offset) {
                        if (offset + bytes.Length > u.offset) throw new BridgeError("invalid_offset", "Retry crosses the saved offset.");
                        file.Position = offset; byte[] prior = new byte[bytes.Length]; ReadExactly(file, prior, 0, prior.Length);
                        if (!prior.SequenceEqual(bytes)) throw new BridgeError("chunk_mismatch", "Repeated chunk differs from the original.");
                        return Status(u);
                    }
                    if (file.Length < u.offset) throw new BridgeError("staging_damaged", "Saved transfer data is incomplete.");
                    file.SetLength(u.offset); file.Position = u.offset; file.Write(bytes, 0, bytes.Length); file.Flush(true);
                    long previousOffset = u.offset; u.offset += bytes.Length; try { Save(u); } catch { u.offset = previousOffset; throw; }
                }
                return Status(u);
            }
        }
        public object PutPart(Dictionary<string, object> q, Stream source, long length) {
            Check(true); Upload u = GetUpload(J.Str(q, "uid"), J.Str(q, "actor")); int number = (int)J.Num(q, "number"); string expectedMd5 = J.Str(q, "md5"), expectedSha = J.Str(q, "sha", J.Str(q, "sha256"));
            if (length < 0 || length > 99614720 || number < 1 || number > 10000 || !Regex.IsMatch(expectedMd5, "^[a-f0-9]{32}$") || (expectedSha.Length != 0 && !Regex.IsMatch(expectedSha, "^[a-f0-9]{64}$"))) throw new BridgeError("invalid_part", "Invalid multipart part.");
            lock (u.Gate) {
                if (!u.multipart || u.state != "receiving" || u.name != J.Str(q, "key", u.name)) throw new BridgeError("upload_state", "Multipart upload is not receiving data.");
                if (new DriveInfo(Root).AvailableFreeSpace < length + Reserve) throw new BridgeError("insufficient_space", "Not enough space for this part.");
                string partKey = number.ToString(CultureInfo.InvariantCulture);
                // The manifest stores both the part number and the exact relative path.
                // Keep all GUID bytes while leaving room below the legacy path limit.
                string partName = Convert.ToBase64String(Guid.NewGuid().ToByteArray()).TrimEnd('=').Replace('+','-').Replace('/','_');
                string relative = Join(Parent(u.stage), "part-" + partName); string md5, sha; bool recorded = false; Part prior; u.parts.TryGetValue(partKey, out prior);
                try {
                    using (Guard g = new Guard(this, relative, true, false, true)) using (FileStream output = new FileStream(g.Full, FileMode.CreateNew, FileAccess.Write, FileShare.None)) using (MD5 m = MD5.Create()) using (SHA256 s = SHA256.Create()) {
                        byte[] buffer = new byte[65536]; long remaining = length;
                        while (remaining > 0) { int n = source.Read(buffer, 0, (int)Math.Min(buffer.Length, remaining)); if (n == 0) throw new BridgeError("incomplete_file", "Part upload was interrupted."); output.Write(buffer, 0, n); m.TransformBlock(buffer, 0, n, null, 0); s.TransformBlock(buffer, 0, n, null, 0); remaining -= n; }
                        m.TransformFinalBlock(new byte[0], 0, 0); s.TransformFinalBlock(new byte[0], 0, 0); md5 = J.Hex(m.Hash); sha = J.Hex(s.Hash); output.Flush(true);
                    }
                    if (!J.Equal(md5, expectedMd5) || (expectedSha.Length != 0 && !J.Equal(sha, expectedSha))) throw new BridgeError("hash_mismatch", "Part checksum does not match.");
                    double mtime = (File.GetLastWriteTimeUtc(Absolute(relative)) - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
                    u.parts[partKey] = new Part { number = number, path = relative, size = length, md5 = md5, sha = sha, mtime = mtime }; u.offset = u.parts.Values.Sum(p => p.size); u.size = u.offset; Save(u); recorded = true;
                    if (prior != null && prior.path != relative) { try { DeletePrivate(prior.path); } catch { } }
                    return J.Obj("etag", md5, "md5", md5, "sha", sha, "sha256", sha, "size", length);
                } catch {
                    if (!recorded) { if (prior == null) u.parts.Remove(partKey); else u.parts[partKey] = prior; u.offset = u.parts.Values.Sum(p => p.size); u.size = u.offset; try { DeletePrivate(relative); } catch { } }
                    throw;
                }
            }
        }
        public static void ReadExactly(Stream stream, byte[] bytes, int offset, int count) { while (count > 0) { int n = stream.Read(bytes, offset, count); if (n == 0) throw new BridgeError("incomplete_file", "Request body was interrupted."); offset += n; count -= n; } }
        void HashPayload(Upload u) {
            using (Guard g = new Guard(this, u.stage, false, false, true)) using (SafeFileHandle h = Native.Open(g.Full, true)) using (FileStream file = new FileStream(h, FileAccess.Read)) using (SHA256 sha = SHA256.Create()) using (MD5 md5 = MD5.Create()) {
                if (file.Length != u.size) throw new BridgeError("incomplete_file", "The transfer has a different size.");
                byte[] buffer = new byte[65536]; int n; while ((n = file.Read(buffer, 0, buffer.Length)) > 0) { sha.TransformBlock(buffer, 0, n, null, 0); md5.TransformBlock(buffer, 0, n, null, 0); }
                sha.TransformFinalBlock(new byte[0], 0, 0); md5.TransformFinalBlock(new byte[0], 0, 0); string actual = J.Hex(sha.Hash);
                if (!u.multipart && !J.Equal(actual, u.sha)) throw new BridgeError("hash_mismatch", "The completed file checksum does not match.");
                lock (u.Gate) { u.sha = actual; if (!u.multipart) u.etag = J.Hex(md5.Hash); u.stage_identity = Native.Fingerprint(Native.Stat(h)); }
            }
        }
        void Assemble(Upload u) {
            for (int i = u.assembled; i < u.selection.Count; i++) {
                Part part = u.parts[u.selection[i].ToString(CultureInfo.InvariantCulture)];
                using (Guard destination = new Guard(this, u.stage, false, false, true)) using (Guard source = new Guard(this, part.path, false, false, true))
                using (FileStream output = new FileStream(destination.Full, FileMode.Open, FileAccess.Write, FileShare.Read)) using (SafeFileHandle sourceHandle = Native.Open(source.Full, true)) using (FileStream input = new FileStream(sourceHandle, FileAccess.Read)) using (MD5 hash = MD5.Create()) {
                    if (input.Length != part.size || output.Length < u.assembly_offset) throw new BridgeError("staging_damaged", "Multipart data is incomplete.");
                    output.SetLength(u.assembly_offset); output.Position = u.assembly_offset;
                    byte[] buffer = new byte[65536]; int n; while ((n = input.Read(buffer, 0, buffer.Length)) > 0) { output.Write(buffer, 0, n); hash.TransformBlock(buffer, 0, n, null, 0); }
                    hash.TransformFinalBlock(new byte[0], 0, 0); if (!J.Equal(J.Hex(hash.Hash), part.md5)) throw new BridgeError("hash_mismatch", "A saved part has changed.");
                    output.Flush(true); lock (u.Gate) { u.assembly_offset += part.size; u.assembled = i + 1; Save(u); }
                }
                // The durable assembly offset is saved before freeing this exact private part.
                DeletePrivate(part.path);
            }
        }
        void VerifyStage(Upload u) {
            using (Guard stage = new Guard(this, u.stage, false, false, true)) {
                if (u.stage_identity == null || Native.Fingerprint(stage.Final.Value) != u.stage_identity) throw new BridgeError("staging_damaged", "Verified staging file changed.");
            }
        }
        void RetainPrevious(Upload u) {
            bool retained;
            using (Guard saved = new Guard(this, u.previous_path, true, false, true)) {
                retained = saved.Final.HasValue;
                if (retained && Native.Fingerprint(saved.Final.Value) != u.previous.identity) throw new BridgeError("staging_damaged", "The retained previous version changed. Both saved versions require review.");
            }
            if (!retained) {
                // No final Guard survives this point: its no-delete sharing
                // would prevent our rename. MoveExact rechecks the fingerprint
                // on its DELETE handle while excluding concurrent writers.
                VerifyStage(u);
                MoveExact(u.name, u.previous_path, u.previous.identity, false, true, true);
                SelfTest.Checkpoint("old_retained", u);
            }
            using (Guard saved = new Guard(this, u.previous_path, false, false, true)) {
                if (Native.Fingerprint(saved.Final.Value) != u.previous.identity) throw new BridgeError("staging_damaged", "The retained previous version changed.");
                Entry previous = J.Serializer().Deserialize<Entry>(J.Json(u.previous));
                previous.deleted = true; previous.location = u.previous_path;
                lock (indexGate) { entries[previous.id] = previous; SaveIndex(); }
            }
        }
        void CheckPublishedIdentity(Upload u, Native.Info info, bool fromRenameHandle) {
            string current = Native.Fingerprint(info);
            if (current == u.stage_identity) return;
            // NTFS can inherit the former destination's creation timestamp on rename.
            // Require the staged file ID, size, last write and actual content as well.
            string[] before = u.stage_identity.Split(':');
            string[] after = current.Split(':');
            if (before.Length != 6 || after.Length != 6 || info.Links != 1)
                throw new BridgeError("file_changed", "Unexpected published file.");
            before[2] = after[2];
            if (String.Join(":", before) != current)
                throw new BridgeError("name_exists", "Another file now uses the destination.");
            // A live rename holds the exact verified object. Only recovery must
            // prove the identity of a file found by name after a restart.
            if (!fromRenameHandle)
            using (Guard destination = new Guard(this, u.name))
            using (SafeFileHandle handle = Native.Open(destination.Full, true))
            using (FileStream stream = new FileStream(handle, FileAccess.Read))
            using (SHA256 hash = SHA256.Create()) {
                if (Native.Fingerprint(Native.Stat(handle)) != current ||
                    !J.Equal(J.Hex(hash.ComputeHash(stream)), u.sha) ||
                    Native.Fingerprint(Native.Stat(handle)) != current)
                    throw new BridgeError("file_changed", "The published file changed.");
            }
            lock (u.Gate) { u.stage_identity = current; Save(u); }
        }
        void RecordPublication(Upload u, Native.Info info) {
            if (Native.Fingerprint(info) != u.stage_identity) throw new BridgeError("staging_damaged", "The publication identity changed.");
            Entry finalEntry = Register(u.name, info, u.sha, u.etag);
            finalEntry.metadata = u.metadata; finalEntry.content_type = u.content_type;
            lock (indexGate) SaveIndex();
            lock (u.Gate) {
                u.result_id = finalEntry.id; u.result = EntryInfo(finalEntry);
                if (u.previous != null) u.result["previous_version_id"] = u.previous.id;
                u.state = "committed"; u.offset = u.size; u.error_code = ""; u.error_message = "";
                try { Save(u); } catch { u.state = "publishing"; throw; }
            }
        }
        void Publish(Upload u) {
            Check(true);
            using (Guard parent = new Guard(this, Parent(u.name)))
            using (Guard workspace = new Guard(this, Parent(u.stage), false, false, true)) {
                if (u.state != "publishing") {
                    using (Guard destination = new Guard(this, u.name, true)) {
                        if (u.previous == null) {
                            if (destination.Final.HasValue) throw new BridgeError("name_exists", "Destination appeared during upload. It was not overwritten.");
                        } else {
                            if (!u.replace || !destination.Final.HasValue || Native.Fingerprint(destination.Final.Value) != u.previous.identity)
                                throw new BridgeError("precondition_failed", "The destination changed during upload. It was not overwritten.");
                        }
                    }
                    VerifyStage(u);
                    // This durable intent contains the original identity,
                    // private prior-version path and verified staged identity.
                    // The two no-clobber renames can have a short visible gap.
                    lock (u.Gate) { u.state = "publishing"; Save(u); }
                    SelfTest.Checkpoint("intent_saved", u);
                }
                if (u.previous != null) RetainPrevious(u);
                Native.Info? published = null;
                using (Guard destination = new Guard(this, u.name, true)) {
                    if (destination.Final.HasValue) {
                        CheckPublishedIdentity(u, destination.Final.Value, false);
                        using (SafeFileHandle h = Native.Open(destination.Full, true)) {
                            Native.Info actual = Native.Stat(h);
                            if (Native.Fingerprint(actual) != u.stage_identity) throw new BridgeError("file_changed", "Published file changed while recovering its receipt.");
                            published = actual;
                        }
                    }
                }
                if (!published.HasValue) {
                    VerifyStage(u);
                    published = MoveExact(u.stage, u.name, u.stage_identity, true, false, true);
                    SelfTest.Checkpoint("new_published", u);
                    CheckPublishedIdentity(u, published.Value, true);
                }
                RecordPublication(u, published.Value);
            }
        }
        void CompleteWorker(Upload u) {
            {
                try {
                    if (u.state == "publishing") { Publish(u); return; }
                    if (u.multipart) Assemble(u);
                    HashPayload(u); Publish(u);
                } catch (Exception error) {
                    if (SelfTest.Active) SelfTest.LastWorkerError = SelfTest.Diagnostic(error);
                    bool published = false;
                    if (u.state == "publishing" && u.stage_identity != null) { try { using (Guard g = new Guard(this, u.name, true)) published = g.Final.HasValue && Native.Fingerprint(g.Final.Value) == u.stage_identity; } catch { } }
                    BridgeError known = error as BridgeError;
                    lock (u.Gate) {
                        bool recoverable = u.state == "publishing" && (published || u.previous != null);
                        u.state = recoverable ? "publishing" : "failed"; u.error_code = recoverable ? "operation_pending" : known != null ? known.Code : "storage_error";
                        u.error_message = recoverable ? "Publication requires recovery. The previous version and staged upload were retained; no unrelated destination is overwritten." : known != null ? known.Message : "Windows could not finish this transfer. Saved data was retained.";
                        try { Save(u); } catch { }
                    }
                } finally { lock (u.Gate) u.Working = false; }
            }
        }
        void QueueComplete(Upload u) {
            if (u.Working || u.state == "committed" || u.state == "cancelled" || u.state == "failed") return;
            if (u.disk_serial != null && u.disk_serial != Serial) throw new BridgeError("volume_changed", "This upload belongs to a different Windows disk.");
            if (!u.multipart && u.offset != u.size) throw new BridgeError("incomplete_file", "Upload all file bytes before committing.");
            if (u.state != "publishing") u.state = "verifying"; u.error_code = ""; u.error_message = ""; Save(u); u.Working = true;
            bool queued = false;
            try { queued = ThreadPool.QueueUserWorkItem(delegate { CompleteWorker(u); }); }
            finally { if (!queued) u.Working = false; }
            if (!queued) throw new BridgeError("operation_pending", "The background transfer worker is not available yet. Retry the saved transfer.");
        }
        object Complete(Upload u) { lock (u.Gate) { QueueComplete(u); return Status(u); } }
        object CompleteMultipart(Upload u, Dictionary<string, object> a) {
            lock (u.Gate) {
                if (!u.multipart || u.name != J.Str(a, "key", u.name)) throw new BridgeError("unknown_upload", "Invalid multipart upload.");
                bool replace = J.Bool(a, "replace");
                Dictionary<string, object> expected = J.Get(a, "destination") == null ? J.Obj("exists", false) : J.Map(J.Get(a, "destination"));
                if (!SameDestination(expected, Destination(u))) throw new BridgeError("precondition_failed", "The destination snapshot differs from the original upload.");
                if (u.previous != null && (!u.destination_frozen || !replace)) throw new BridgeError("precondition_failed", "Replacing an existing file requires its frozen revision and an explicit conditional completion.");
                if ((u.completion_frozen || u.selection.Count > 0) && replace != u.replace) throw new BridgeError("idempotency_conflict", "The completion policy is already fixed.");
                List<int> selection = new List<int>(); List<byte> md5s = new List<byte>(); long size = 0;
                foreach (object raw in J.Arr(J.Get(a, "selection"))) {
                    object[] pair = J.Arr(raw); if (pair.Length != 2) throw new BridgeError("invalid_part", "Invalid multipart selection.");
                    int number = Convert.ToInt32(pair[0]); string etag = Convert.ToString(pair[1]).Trim('"'); Part part;
                    if ((selection.Count > 0 && number <= selection[selection.Count - 1]) || !u.parts.TryGetValue(number.ToString(CultureInfo.InvariantCulture), out part) || !J.Equal(part.md5, etag)) throw new BridgeError("invalid_part", "Multipart part is missing or changed.");
                    if (selection.Count > 0 && u.parts[selection[selection.Count - 1].ToString(CultureInfo.InvariantCulture)].size < 5242880) throw new BridgeError("invalid_part", "Only the last multipart part may be smaller than 5 MiB.");
                    selection.Add(number); size += part.size; for (int i = 0; i < etag.Length; i += 2) md5s.Add(Convert.ToByte(etag.Substring(i, 2), 16));
                }
                if (selection.Count == 0) throw new BridgeError("invalid_part", "Select at least one part.");
                if (u.selection.Count > 0 && !u.selection.SequenceEqual(selection)) throw new BridgeError("idempotency_conflict", "Multipart completion selection already fixed.");
                u.selection = selection; u.size = size; u.replace = replace; u.completion_frozen = true; using (MD5 md5 = MD5.Create()) u.etag = J.Hex(md5.ComputeHash(md5s.ToArray())) + "-" + selection.Count;
                QueueComplete(u); return Status(u);
            }
        }
        object Abort(Upload u) {
            lock (u.Gate) {
                if (u.state == "committed" || u.state == "publishing" || u.Working) throw new BridgeError("upload_state", "This transfer cannot be cancelled now.");
                u.state = "cancelled"; Save(u);
                foreach (string relative in u.parts.Values.Select(p => p.path).Concat(new[] { u.stage }).Distinct()) DeletePrivate(relative);
                return Status(u);
            }
        }
        void CopyTree(string source, string destination, ref int budget, int depth = 0, string expected = null) {
            if (--budget < 0 || depth > 64) throw new BridgeError("volume_listing_limit", "The folder is too large for one copy operation.");
            using (Guard src = new Guard(this, source)) using (Guard dst = new Guard(this, destination, true, false, true)) {
                if (expected != null && !J.Equal(Native.Fingerprint(src.Final.Value), expected)) throw new BridgeError("file_changed", "Source changed before copying.");
                if (dst.Final.HasValue) throw new BridgeError("name_exists", "Copy destination already exists.");
                if (Native.IsDirectory(src.Final.Value)) {
                    Directory.CreateDirectory(dst.Full);
                    foreach (string child in Directory.EnumerateFileSystemEntries(src.Full)) {
                        string name = Path.GetFileName(child); if (name.StartsWith(".portable-kvm-", StringComparison.OrdinalIgnoreCase)) continue;
                        CopyTree(Join(source, name), Join(destination, name), ref budget, depth + 1);
                    }
                } else {
                    using (SafeFileHandle h = Native.Open(src.Full, true)) using (FileStream input = new FileStream(h, FileAccess.Read)) using (FileStream output = new FileStream(dst.Full, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { if (!J.Equal(Native.Fingerprint(Native.Stat(h)), Native.Fingerprint(src.Final.Value))) throw new BridgeError("file_changed", "Source changed before copying."); input.CopyTo(output, 65536); output.Flush(true); }
                }
            }
        }
        object TreeAction(Dictionary<string, object> a) {
            Check(true); string action = J.Str(a, "action"), request = J.Str(a, "request_id"), destination = Clean(J.Str(a, "destination"), true), name = J.Str(a, "name");
            if (!new[] { "copy", "move", "rename", "delete", "restore" }.Contains(action)) throw new BridgeError("volume_unsupported", "This Windows disk operation is not enabled.");
            if (request.Length == 0 || request.Length > 128) throw new BridgeError("invalid_action", "An operation identifier is required.");
            if (name.Length > 0) { Clean(name); if (name.IndexOf('/') >= 0) throw new BridgeError("invalid_path", "A single name is required."); }
            string[] ids = J.Arr(J.Get(a, "entries")).Select(x => J.Str(J.Map(x), "id")).Distinct().ToArray();
            if (ids.Length == 0 || ids.Length > 500 || (action == "rename" && (ids.Length != 1 || name.Length == 0))) throw new BridgeError("invalid_action", "Invalid selection.");
            string fingerprint = J.Hash(J.Json(J.Obj("action", action, "ids", ids, "destination", destination, "name", name))); ActionRecord record;
            lock (indexGate) {
                if (actions.TryGetValue(request, out record)) { if (record.request != fingerprint) throw new BridgeError("idempotency_conflict", "Operation identifier already used."); }
                else {
                    record = new ActionRecord { id = request, request = fingerprint, action = action };
                    foreach (string id in ids) {
                        Entry e = GetEntry(id, action == "restore"); using (Guard g = Verify(e)) { }
                        if (action != "copy" && uploads.Values.Any(u => (u.state == "receiving" || u.state == "verifying" || u.state == "publishing") && (u.name.Equals(e.path, StringComparison.OrdinalIgnoreCase) || u.name.StartsWith(e.path + "/", StringComparison.OrdinalIgnoreCase)))) throw new BridgeError("upload_busy", "This item contains an active upload.");
                        if (action == "restore" && !e.deleted) throw new BridgeError("invalid_action", "This item is not in the trash.");
                        string target = action == "rename" ? Join(Parent(e.path), name) : action == "delete" ? Join(MakeWorkspace(Parent(e.path), J.Id(), "trash"), Name(e.path)) : action == "restore" ? (destination.Length != 0 || name.Length != 0 ? Join(destination, name.Length != 0 ? name : Name(e.path)) : e.path) : Join(destination, Name(e.path));
                        if (target.Equals(e.location, StringComparison.OrdinalIgnoreCase) || (e.type == "directory" && target.StartsWith(e.path + "/", StringComparison.OrdinalIgnoreCase))) throw new BridgeError("invalid_action", "An item cannot be copied or moved inside itself.");
                        using (Guard targetGuard = new Guard(this, target, true, false, action == "delete")) if (targetGuard.Final.HasValue) throw new BridgeError("name_exists", "Destination already exists.");
                        record.steps.Add(new ActionStep { id = id, source = e.location, target = target, fingerprint = e.identity, kind = e.type, state = "pending" });
                    }
                    actions[request] = record; Save(record);
                }
            }
            lock (record.Gate) {
                if (record.completed) return J.Obj("completed", true, "steps", record.steps.Count);
                foreach (ActionStep step in record.steps) {
                    if (step.state == "done") continue; Entry entry = GetEntry(step.id, action == "restore" || action == "delete");
                    using (Guard target = new Guard(this, step.target, true, false, action == "delete")) {
                        if (target.Final.HasValue) {
                            string expected = action == "copy" ? step.published_fingerprint : step.fingerprint;
                            if (expected == null || Native.Fingerprint(target.Final.Value) != expected) throw new BridgeError("name_exists", "Destination changed; it was not overwritten.");
                        } else if (action == "copy") {
                            if (step.stage == null) { step.stage = Join(MakeWorkspace(Parent(step.target), J.Id(), "copy"), Name(step.target)); Save(record); }
                            using (Guard source = Verify(entry)) { }
                            using (Guard stage = new Guard(this, step.stage, true, false, true)) {
                                if (stage.Final.HasValue && step.published_fingerprint == null) throw new BridgeError("operation_incomplete", "An interrupted folder copy remains in private staging. Retry with a new operation after reviewing it.");
                            }
                            if (step.published_fingerprint == null) {
                                int budget = 100000; CopyTree(entry.path, step.stage, ref budget, 0, entry.identity);
                                using (Guard stage = new Guard(this, step.stage, false, false, true)) step.published_fingerprint = Native.Fingerprint(stage.Final.Value);
                                Save(record);
                            }
                            MoveExact(step.stage, step.target, step.published_fingerprint, true, false);
                        } else {
                            using (Guard source = Verify(entry)) { }
                            MoveExact(step.source, step.target, step.fingerprint, action == "restore", action == "delete");
                        }
                    }
                    lock (indexGate) {
                        if (action == "delete") { entry.deleted = true; entry.location = step.target; }
                        else if (action == "restore") { entry.deleted = false; entry.path = step.target; entry.location = step.target; }
                        else if (action != "copy") { entry.path = step.target; entry.location = step.target; }
                        using (Guard final = new Guard(this, step.target, false, false, action == "delete")) {
                            if (action == "copy") Register(step.target, final.Final.Value);
                            else { entry.identity = Native.Fingerprint(final.Final.Value); entry.token = Native.Token(final.Final.Value); entry.revision = J.Hash(Serial + "|" + entry.path + "|" + entry.identity); }
                        }
                        SaveIndex(); step.state = "done"; Save(record);
                    }
                }
                record.completed = true; Save(record); return J.Obj("completed", true, "steps", record.steps.Count);
            }
        }
        public object Rpc(string method, Dictionary<string, object> a) {
            switch (method) {
                case "explorer": return Explorer(a);
                case "capacity": return Capacity();
                case "info": { string key = Clean(J.Str(a, "key").TrimEnd('/'), true); using (Guard g = new Guard(this, key)) { Entry entry = Register(key, g.Final.Value); lock (indexGate) SaveIndex(); return ObjectInfo(entry); } }
                case "object_info": return ObjectInfo(GetEntry(J.Str(a, "id")));
                case "mkdir": return Mkdir(J.Str(a, "path").TrimEnd('/'));
                case "remove_empty_folder": {
                    string path = Clean(J.Str(a, "path").TrimEnd('/')); Entry entry;
                    using (Guard g = new Guard(this, path)) {
                        if (!Native.IsDirectory(g.Final.Value)) throw new BridgeError("invalid_path", "Select a folder.");
                        foreach (string child in Directory.EnumerateFileSystemEntries(g.Full)) if (!Path.GetFileName(child).StartsWith(".portable-kvm-", StringComparison.OrdinalIgnoreCase)) throw new BridgeError("directory_not_empty", "The folder is not empty.");
                        lock (indexGate) if (uploads.Values.Any(u => (u.state == "receiving" || u.state == "verifying" || u.state == "publishing") && u.name.StartsWith(path + "/", StringComparison.OrdinalIgnoreCase))) throw new BridgeError("upload_busy", "This folder has an active upload.");
                        entry = Register(path, g.Final.Value);
                    }
                    return TreeAction(J.Obj("action", "delete", "request_id", "rmdir-" + entry.id, "entries", new[] { J.Obj("id", entry.id) }));
                }
                case "tree_action": return TreeAction(a);
                case "begin_path": return Status(Begin(a, false));
                case "status": case "mp_status": { Upload u = LookupUpload(a); lock (u.Gate) { if ((u.state == "verifying" || u.state == "publishing") && !u.Working && String.IsNullOrEmpty(u.error_code)) QueueComplete(u); return Status(u); } }
                case "uploads": case "owner_uploads": { lock (indexGate) return uploads.Values.Where(u => u.state != "committed" && u.state != "cancelled" && (method == "owner_uploads" || u.actor == J.Str(a, "actor"))).Skip((int)J.Num(a, "offset")).Take(200).Select(u => { Dictionary<string, object> result = J.Map(Status(u)); if (method == "owner_uploads") result["actor"] = u.actor; return result; }).ToArray(); }
                case "commit": return Complete(LookupUpload(a));
                case "abort": case "mp_abort": return Abort(LookupUpload(a));
                case "owner_abort": return Abort(LookupUpload(a, true));
                case "mp_create": return Begin(a, true).id;
                case "mp_parts": { Upload u = LookupUpload(a); lock (u.Gate) return Parts(u); }
                case "mp_complete": return CompleteMultipart(LookupUpload(a), a);
                case "mp_list": { lock (indexGate) return uploads.Values.Where(u => u.multipart && u.state != "committed" && u.state != "cancelled" && u.actor == J.Str(a, "actor") && u.name.StartsWith(J.Str(a, "prefix"), StringComparison.Ordinal)).Select(u => J.Obj("id", u.id, "key", u.name, "state", u.state)).ToArray(); }
                default: throw new BridgeError("volume_unsupported", "This Windows bridge operation is not enabled.");
            }
        }
        public void SendFile(Dictionary<string, object> q, Request request) {
            Entry entry = GetEntry(J.Str(q, "id")); if (entry.type != "file") throw new BridgeError("invalid_path", "Select a file.");
            if (J.Str(q, "revision", entry.revision) != entry.revision) throw new BridgeError("file_changed", "The requested revision has changed.");
            long start = J.Num(q, "start"), end = J.Num(q, "end", entry.size);
            if (start < 0 || end < start || end > entry.size) throw new BridgeError("invalid_range", "Invalid byte range.");
            using (Guard g = Verify(entry)) using (SafeFileHandle h = Native.Open(g.Full, true)) using (FileStream file = new FileStream(h, FileAccess.Read)) {
                if (Native.Fingerprint(Native.Stat(h)) != entry.identity) throw new BridgeError("file_changed", "The requested file changed.");
                request.Header(200, "application/octet-stream", end - start); file.Position = start; long remaining = end - start; byte[] bytes = new byte[65536];
                while (remaining > 0) { int n = file.Read(bytes, 0, (int)Math.Min(bytes.Length, remaining)); if (n == 0) throw new BridgeError("incomplete_file", "The file became incomplete."); request.Stream.Write(bytes, 0, n); remaining -= n; }
            }
        }
    }

    static class SelfTest {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool CreateHardLink(string link, string existing, IntPtr security);
        internal static volatile bool Active;
        internal static string LastWorkerError;
        internal static Action<string, Upload> FailurePoint;
        internal static void Checkpoint(string name, Upload upload) { Action<string, Upload> test = FailurePoint; if (Active && test != null) test(name, upload); }
        internal static string Diagnostic(Exception error) {
            StringBuilder result = new StringBuilder(error.ToString());
            for (Exception current = error; current != null; current = current.InnerException) {
                if (current is Win32Exception) result.Append(" [Win32=" + ((Win32Exception)current).NativeErrorCode + "]");
                foreach (DictionaryEntry item in current.Data) result.Append(" [" + item.Key + "=" + item.Value + "]");
            }
            return result.ToString();
        }
        static void Assert(bool value, string message) { if (!value) throw new Exception("Self-test: " + message); }
        static string Hash(byte[] bytes) { using (SHA256 h = SHA256.Create()) return J.Hex(h.ComputeHash(bytes)); }
        static Dictionary<string, object> Wait(Disk disk, string id, string actor) {
            DateTime deadline = DateTime.UtcNow.AddSeconds(15);
            while (DateTime.UtcNow < deadline) { Dictionary<string, object> row = J.Map(disk.Rpc("status", J.Obj("uid", id, "actor", actor))); string state = J.Str(row, "state"); if (state == "committed" || state == "failed") return row; Thread.Sleep(30); }
            throw new Exception("Self-test: commit timed out.");
        }
        static Dictionary<string, object> WaitIdle(Disk disk, Dictionary<string, object> manifest) {
            DateTime deadline = DateTime.UtcNow.AddSeconds(15);
            while (DateTime.UtcNow < deadline) {
                Dictionary<string, object> row = J.Map(disk.Rpc("mp_status", manifest));
                if (!J.Bool(row, "working") && (J.Str(row, "state") == "committed" || J.Str(row, "state") == "failed" || J.Str(row, "error_code").Length != 0)) return row;
                Thread.Sleep(20);
            }
            throw new Exception("Self-test: saved publication did not become idle.");
        }
        static Dictionary<string, object> Expected(Disk disk, string path) {
            Dictionary<string, object> info = J.Map(disk.Rpc("info", J.Obj("key", path)));
            return J.Obj("exists", true, "id", J.Str(info, "id"), "revision", J.Str(info, "revision"));
        }
        static Dictionary<string, object> StageReplacement(Disk disk, string path, byte[] payload, Dictionary<string, object> expected) {
            string actor = "replace-selftest", uid = Convert.ToString(disk.Rpc("mp_create", J.Obj("actor", actor, "key", path, "destination", expected)));
            string md5; using (MD5 h = MD5.Create()) md5 = J.Hex(h.ComputeHash(payload));
            using (MemoryStream stream = new MemoryStream(payload)) disk.PutPart(J.Obj("uid", uid, "actor", actor, "key", path, "number", 1, "md5", md5, "sha", Hash(payload)), stream, payload.Length);
            return J.Obj("uid", uid, "actor", actor, "key", path, "destination", expected, "replace", true, "selection", new object[] { new object[] { 1, md5 } });
        }
        static Upload Saved(Disk disk, Dictionary<string, object> manifest) { return J.Read<Upload>(Path.Combine(disk.StateDir, "upload-" + J.Str(manifest, "uid") + ".json")); }
        static void ReplacementTests(ref Disk disk, Dictionary<string, object> config, Dictionary<string, object> root, string prefix, List<string> passed) {
            byte[] old = Encoding.UTF8.GetBytes("original bytes retained"), fresh = Encoding.UTF8.GetBytes("replacement bytes verified"), foreign = Encoding.UTF8.GetBytes("unrelated writer wins");
            string webPath = prefix + "/web-replace.txt";
            File.WriteAllBytes(disk.Absolute(webPath), old);
            string webId = J.Str(Expected(disk, webPath), "id");
            Dictionary<string, object> web = J.Obj("actor","web","request_id","web-1","path",webPath,"size",fresh.Length,"sha256",Hash(fresh),"replace_id",webId);
            string webUid = J.Str(J.Map(disk.Rpc("begin_path", web)),"id");
            disk.Append(J.Obj("uid",webUid,"actor","web","offset",0),fresh);
            disk.Rpc("commit",J.Obj("uid",webUid,"actor","web"));
            Assert(J.Str(Wait(disk,webUid,"web"),"state")=="committed" && File.ReadAllBytes(disk.Absolute(webPath)).SequenceEqual(fresh), "conditional web replacement");
            web["request_id"]="web-2";
            bool stale=false;
            try { disk.Rpc("begin_path",web); } catch (BridgeError ex) { stale=ex.Code=="precondition_failed"; }
            Assert(stale,"stale web destination");
            disk.Rpc("tree_action", J.Obj("action","restore","request_id","web-restore","destination",prefix,"name","web-old.txt","entries",new[]{J.Obj("id",webId)}));
            Assert(File.ReadAllBytes(disk.Absolute(prefix+"/web-old.txt")).SequenceEqual(old),"previous web version");
            passed.Add("web replacement, stale listing and prior-version restore");
            string path = prefix + "/replace.txt"; File.WriteAllBytes(disk.Absolute(path), old);
            Dictionary<string, object> expected = Expected(disk, path), manifest = StageReplacement(disk, path, fresh, expected);
            disk.Rpc("mp_complete", manifest); Dictionary<string, object> done = WaitIdle(disk, manifest);
            Assert(J.Str(done, "state") == "committed", "conditional replacement: " + J.Str(done, "error_message"));
            Upload saved = Saved(disk, manifest);
            Assert(File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(fresh), "replacement content differs");
            Assert(File.ReadAllBytes(disk.Absolute(saved.previous_path)).SequenceEqual(old), "previous bytes were not retained");
            disk.Rpc("tree_action", J.Obj("action", "restore", "request_id", "replacement-restore", "destination", prefix, "name", "restored-prior.txt", "entries", new[] { J.Obj("id", J.Str(expected, "id")) }));
            Assert(File.ReadAllBytes(disk.Absolute(prefix + "/restored-prior.txt")).SequenceEqual(old), "previous version cannot be restored");
            File.WriteAllBytes(disk.Absolute(path), foreign);
            Assert(J.Str(J.Map(disk.Rpc("mp_complete", manifest)), "state") == "committed", "completion replay inspected a later file");
            Assert(File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(foreign), "receipt replay changed a later file");
            passed.Add("conditional replacement, prior-version restore, immutable completion");

            path = prefix + "/stale-create.txt"; File.WriteAllBytes(disk.Absolute(path), old); expected = Expected(disk, path); File.WriteAllBytes(disk.Absolute(path), foreign);
            bool rejected = false; try { StageReplacement(disk, path, fresh, expected); } catch (BridgeError ex) { rejected = ex.Code == "precondition_failed"; }
            Assert(rejected && File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(foreign), "stale creation snapshot was accepted");
            path = prefix + "/changed-during-upload.txt"; File.WriteAllBytes(disk.Absolute(path), old); expected = Expected(disk, path); manifest = StageReplacement(disk, path, fresh, expected); File.WriteAllBytes(disk.Absolute(path), foreign);
            disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest);
            Assert(J.Str(done, "state") == "failed" && J.Str(done, "error_code") == "precondition_failed", "intervening edit did not conflict");
            saved = Saved(disk, manifest);
            Assert(File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(foreign) && File.ReadAllBytes(disk.Absolute(saved.stage)).SequenceEqual(fresh), "conflict changed unrelated bytes or discarded staging");
            passed.Add("stale snapshot and intervening edit reject replacement");

            foreach (string checkpoint in new[] { "old_retained", "new_published" }) {
                path = prefix + "/restart-" + checkpoint + ".txt"; File.WriteAllBytes(disk.Absolute(path), old); manifest = StageReplacement(disk, path, fresh, Expected(disk, path));
                string point = checkpoint;
                FailurePoint = delegate(string step, Upload u) { if (step == point) { FailurePoint = null; throw new IOException("Injected publication interruption"); } };
                disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest); FailurePoint = null;
                saved = Saved(disk, manifest);
                Assert(saved.state == "publishing" && J.Str(done, "error_code") == "operation_pending", "partial publication became terminal");
                Assert(File.ReadAllBytes(disk.Absolute(saved.previous_path)).SequenceEqual(old), "interruption lost previous bytes");
                disk = new Disk(config, root, J.Id()); disk.RecoverPending(); done = WaitIdle(disk, manifest);
                Assert(J.Str(done, "state") == "committed" && File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(fresh), "restart did not recover exact publication");
                saved = Saved(disk, manifest); Assert(File.ReadAllBytes(disk.Absolute(saved.previous_path)).SequenceEqual(old), "recovery lost previous version");
            }
            passed.Add("restart recovery after each publication rename");

            path = prefix + "/gap-conflict.txt"; File.WriteAllBytes(disk.Absolute(path), old); manifest = StageReplacement(disk, path, fresh, Expected(disk, path)); string absolute = disk.Absolute(path);
            FailurePoint = delegate(string step, Upload u) { if (step == "old_retained") { FailurePoint = null; File.WriteAllBytes(absolute, foreign); } };
            disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest); FailurePoint = null; saved = Saved(disk, manifest);
            Assert(saved.state == "publishing" && File.ReadAllBytes(absolute).SequenceEqual(foreign), "gap occupant was overwritten");
            Assert(File.ReadAllBytes(disk.Absolute(saved.previous_path)).SequenceEqual(old) && File.ReadAllBytes(disk.Absolute(saved.stage)).SequenceEqual(fresh), "gap conflict discarded a version");
            disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest);
            Assert(J.Str(done, "error_code") == "operation_pending" && File.ReadAllBytes(absolute).SequenceEqual(foreign), "retry overwrote the gap occupant");
            File.Delete(absolute); disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest);
            Assert(J.Str(done, "state") == "committed" && File.ReadAllBytes(absolute).SequenceEqual(fresh), "saved upload cannot resume after conflict is resolved");
            passed.Add("foreign gap occupant retained across completion retry");

            path = prefix + "/receipt-race.txt"; File.WriteAllBytes(disk.Absolute(path), old); manifest = StageReplacement(disk, path, fresh, Expected(disk, path)); absolute = disk.Absolute(path);
            FailurePoint = delegate(string step, Upload u) { if (step == "new_published") { FailurePoint = null; File.WriteAllBytes(absolute, foreign); } };
            disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest); FailurePoint = null;
            Assert(J.Str(done, "state") == "committed", "exact publication receipt was lost");
            Assert(J.Str(J.Map(J.Get(done, "result")), "sha256") == Hash(fresh), "receipt checksum followed a later path occupant");
            Dictionary<string, object> current = J.Map(disk.Rpc("info", J.Obj("key", path)));
            Assert(J.Str(current, "sha256").Length == 0 && File.ReadAllBytes(absolute).SequenceEqual(foreign), "later file inherited another publication checksum");
            passed.Add("publication receipt bound to exact rename handle");

            path = prefix + "/sharing-conflict.txt"; File.WriteAllBytes(disk.Absolute(path), old); manifest = StageReplacement(disk, path, fresh, Expected(disk, path)); absolute = disk.Absolute(path);
            using (FileStream busy = new FileStream(absolute, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite | FileShare.Delete)) {
                disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest);
                Assert(J.Str(done, "error_code") == "operation_pending", "an open writer was bypassed");
            }
            Assert(File.ReadAllBytes(absolute).SequenceEqual(old), "sharing conflict moved the original");
            disk.Rpc("mp_complete", manifest); done = WaitIdle(disk, manifest);
            Assert(J.Str(done, "state") == "committed" && File.ReadAllBytes(absolute).SequenceEqual(fresh), "publication could not resume after writer closed");
            passed.Add("existing writer sharing lock protects conditional replacement");

            if (new DriveInfo(disk.Root).DriveFormat.Equals("NTFS", StringComparison.OrdinalIgnoreCase)) {
                path = prefix + "/hardlink-source.txt"; File.WriteAllBytes(disk.Absolute(path), old);
                Assert(CreateHardLink(disk.Absolute(prefix + "/hardlink-alias.txt"), disk.Absolute(path), IntPtr.Zero), "hardlink fixture creation failed: " + Marshal.GetLastWin32Error());
                expected = Expected(disk, path); rejected = false;
                try { StageReplacement(disk, path, fresh, expected); } catch (BridgeError ex) { rejected = ex.Code == "precondition_failed"; }
                Assert(rejected && File.ReadAllBytes(disk.Absolute(path)).SequenceEqual(old), "a hardlinked prior version was accepted");
                passed.Add("hardlinked prior version fails closed");
            }
        }
        public static int Run() {
            Active = true; LastWorkerError = null;
            string directory = Path.Combine(Path.GetTempPath(), "KvmBridgeTest-" + J.Id()); string state = Path.Combine(directory, "state"), data = Path.Combine(directory, "data"); List<string> passed = new List<string>();
            try {
                J.PrivateDirectory(directory); Directory.CreateDirectory(data); string volume = Path.GetPathRoot(directory), prefix = data.Substring(volume.Length).Replace('\\', '/');
                string bindingProbe = Path.Combine(directory, new string('b', Math.Max(12, 223 - directory.Length)) + ".json");
                J.Atomic(bindingProbe, "first", true);
                J.Atomic(bindingProbe, "second", true);
                Assert(J.Read<string>(bindingProbe) == "first", "binding overwritten by competing creation");
                J.Atomic(bindingProbe, "updated");
                Assert(J.Read<string>(bindingProbe) == "updated", "long state file not replaced");
                passed.Add("long state path and first-writer retention");
                Dictionary<string, object> config = J.Obj("host_id", J.Id(), "state_directory", state, "exclude_paths", new[] { state });
                Dictionary<string, object> root = J.Obj("id", "test", "label", "Test", "path", volume, "volumeSerial", Native.Serial(volume), "writable", true);
                Disk disk = new Disk(config, root, J.Id()); string actor = "selftest"; byte[] payload = new byte[131071]; new Random(7102).NextBytes(payload);
                string probe = prefix + "/workspace-check";
                disk.Rpc("mkdir", J.Obj("path", probe));
                string privatePath = disk.Absolute(probe + "/" + disk.Workspace);
                Directory.CreateDirectory(privatePath);
                DirectorySecurity inherited = Directory.GetAccessControl(privatePath);
                inherited.SetAccessRuleProtection(false, true); Directory.SetAccessControl(privatePath, inherited);
                Assert(!Directory.GetAccessControl(privatePath).AreAccessRulesProtected, "fixture should inherit");
                string marker = Path.Combine(privatePath, "keep.txt");
                File.WriteAllText(marker, "keep");
                bool refused = false;
                try { disk.Rpc("begin_path", J.Obj("actor", actor, "request_id", "occupied", "path", probe + "/nested.txt", "size", payload.Length, "sha256", Hash(payload))); }
                catch (BridgeError ex) { refused = ex.Code == "access_denied"; }
                Assert(refused && File.ReadAllText(marker) == "keep" && !Directory.GetAccessControl(privatePath).AreAccessRulesProtected, "occupied workspace changed");
                File.Delete(marker);
                passed.Add("nonempty inherited workspace remains untouched");
                byte[] sample = new byte[127];
                var tiny = J.Map(disk.Rpc("begin_path", J.Obj("actor", actor, "request_id", "nested", "path", probe + "/nested.txt", "size", sample.Length, "sha256", Hash(sample))));
                Assert(Directory.GetAccessControl(privatePath).AreAccessRulesProtected, "incomplete workspace still inherits");
                string nested = J.Str(tiny, "id");
                disk.Append(J.Obj("uid", nested, "actor", actor, "offset", 0), sample);
                disk.Rpc("commit", J.Obj("uid", nested, "actor", actor));
                Assert(J.Str(Wait(disk, nested, actor), "state") == "committed", "nested upload");
                Assert(File.ReadAllBytes(Path.Combine(data, "workspace-check", "nested.txt")).SequenceEqual(sample), "nested bytes");
                passed.Add("protect interrupted workspace and upload inside a new folder");
                string path = prefix + "/unicode-\u0442\u0435\u0441\u0442.txt";
                Dictionary<string, object> begin = J.Map(disk.Rpc("begin_path", J.Obj("actor", actor, "request_id", "native-1", "path", path, "size", payload.Length, "sha256", Hash(payload)))); string uid = J.Str(begin, "id");
                byte[] first = payload.Take(65536).ToArray(), second = payload.Skip(65536).ToArray();
                disk.Append(J.Obj("uid", uid, "actor", actor, "offset", 0), first); disk.Append(J.Obj("uid", uid, "actor", actor, "offset", 0), first);
                bool rejected = false; try { disk.Append(J.Obj("uid", uid, "actor", actor, "offset", 0), new byte[first.Length]); } catch (BridgeError ex) { rejected = ex.Code == "chunk_mismatch"; } Assert(rejected, "changed chunk retry was accepted"); passed.Add("append retry identity");
                Disk restarted = new Disk(config, root, J.Id()); Assert(restarted.Generation != disk.Generation, "boot generation did not change");
                Assert(restarted.Id == disk.Id && Regex.IsMatch(disk.Id, "^v2[a-f0-9]{24}$"), "legacy disk binding changed");
                restarted.Check();
                var otherConfig = new Dictionary<string, object>(config);
                otherConfig["state_directory"] = Path.Combine(directory, "second-host");
                var other = new Disk(otherConfig, root, J.Id());
                Assert(other.Id != disk.Id, "legacy grant shared across PCs");
                J.Atomic(Path.Combine(other.StateDir, "volume-" + other.Id + ".json"), new string('0', 64));
                bool mismatch = false;
                try { other.Check(); } catch (BridgeError ex) { mismatch = ex.Code == "volume_changed"; }
                Assert(mismatch, "replacement volume accepted");
                var modern = new Dictionary<string, object>(root);
                modern["id"] = "v2" + J.Id().Substring(0,24);
                Assert(new Disk(config, modern, J.Id()).Id == J.Str(modern,"id"), "modern binding changed");
                passed.Add("stable grants across restarts, isolated PCs and replacement media");
                disk = restarted;
                disk.Append(J.Obj("uid", uid, "actor", actor, "offset", first.Length), second); disk.Rpc("commit", J.Obj("uid", uid, "actor", actor)); Dictionary<string, object> done = Wait(disk, uid, actor);
                Assert(J.Str(done, "state") == "committed", "native commit: " + J.Str(done, "error_message")); Assert(Hash(File.ReadAllBytes(disk.Absolute(path))) == Hash(payload), "native file checksum"); passed.Add("durable native upload and exact handle publish");
                rejected = false; try { disk.Rpc("begin_path", J.Obj("actor", actor, "request_id", "conflict", "path", path, "size", payload.Length, "sha256", Hash(payload))); } catch (BridgeError ex) { rejected = ex.Code == "name_exists"; } Assert(rejected, "existing destination was not protected"); passed.Add("no-clobber destination");
                rejected = false; try { disk.Rpc("explorer", J.Obj("path", "../Windows")); } catch (BridgeError ex) { rejected = ex.Code == "invalid_path"; } Assert(rejected, "path traversal was accepted");
                rejected = false; try { disk.Rpc("explorer", J.Obj("path", state.Substring(volume.Length).Replace('\\', '/'))); } catch (BridgeError ex) { rejected = ex.Code == "access_denied"; } Assert(rejected, "private connector state was exported"); passed.Add("path and private-state guards");
                Dictionary<string, object> info = J.Map(disk.Rpc("info", J.Obj("key", path))); string oid = J.Str(info, "id");
                disk.Rpc("mkdir", J.Obj("path", prefix + "/target"));
                Dictionary<string, object> copy = J.Obj("action", "copy", "request_id", "copy-1", "destination", prefix + "/target", "entries", new[] { J.Obj("id", oid) });
                disk.Rpc("tree_action", copy); disk.Rpc("tree_action", copy);
                Assert(File.Exists(disk.Absolute(path)) && Hash(File.ReadAllBytes(Path.Combine(data, "target", Path.GetFileName(disk.Absolute(path))))) == Hash(payload), "copy changed source or destination"); passed.Add("copy and idempotent retry preserve source");
                disk.Rpc("tree_action", J.Obj("action", "rename", "request_id", "rename-1", "name", "renamed.txt", "entries", new[] { J.Obj("id", oid) }));
                disk.Rpc("tree_action", J.Obj("action", "delete", "request_id", "trash-1", "entries", new[] { J.Obj("id", oid) })); Assert(!File.Exists(Path.Combine(data, "renamed.txt")), "trash did not remove visible name");
                disk.Rpc("tree_action", J.Obj("action", "restore", "request_id", "restore-1", "entries", new[] { J.Obj("id", oid) })); Assert(Hash(File.ReadAllBytes(Path.Combine(data, "renamed.txt"))) == Hash(payload), "trash restore changed bytes"); passed.Add("handle rename, trash, restore");
                byte[] part1 = new byte[5242880], part2 = new byte[777]; new Random(82).NextBytes(part1); new Random(83).NextBytes(part2);
                string mpPath = prefix + "/multipart.bin", mp = Convert.ToString(disk.Rpc("mp_create", J.Obj("actor", actor, "key", mpPath, "ct", "application/octet-stream", "metadata", J.Obj())));
                string[] md5 = new string[2]; byte[][] partBytes = new[] { part1, part2 };
                foreach (int i in new[] { 1, 0, 1 }) { using (MD5 h = MD5.Create()) md5[i] = J.Hex(h.ComputeHash(partBytes[i])); using (MemoryStream stream = new MemoryStream(partBytes[i])) disk.PutPart(J.Obj("uid", mp, "actor", actor, "key", mpPath, "number", i + 1, "md5", md5[i], "sha", Hash(partBytes[i])), stream, partBytes[i].Length); }
                rejected = false; try { disk.Rpc("mp_status", J.Obj("uid", mp, "actor", actor, "key", mpPath + ".wrong")); } catch (BridgeError ex) { rejected = ex.Code == "unknown_upload"; } Assert(rejected, "multipart key mismatch was accepted");
                Dictionary<string, object> complete = J.Obj("uid", mp, "actor", actor, "key", mpPath, "selection", new object[] { new object[] { 1, md5[0] }, new object[] { 2, md5[1] } });
                disk.Rpc("mp_complete", complete); done = Wait(disk, mp, actor); Assert(J.Str(done, "state") == "committed", "multipart commit: " + J.Str(done, "error_message"));
                Assert(File.ReadAllBytes(disk.Absolute(mpPath)).SequenceEqual(part1.Concat(part2)), "multipart bytes or ordering changed");
                File.Delete(disk.Absolute(mpPath)); Assert(J.Str(J.Map(disk.Rpc("mp_complete", complete)), "state") == "committed", "completed receipt depended on later file state"); passed.Add("multipart out-of-order retry, local assembly, immutable receipt");
                disk.Rpc("mkdir", J.Obj("path", prefix + "/empty")); disk.Rpc("remove_empty_folder", J.Obj("path", prefix + "/empty")); Assert(!Directory.Exists(Path.Combine(data, "empty")), "empty folder removal failed"); passed.Add("empty folder safe removal");
                ReplacementTests(ref disk, config, root, prefix, passed);
                Directory.Delete(directory, true); Console.WriteLine(J.Json(J.Obj("ok", true, "tests", passed, "fixture_cleaned", true))); return 0;
            } catch (Exception error) { Console.WriteLine(J.Json(J.Obj("ok", false, "tests", passed, "error", error.Message, "exception", error.GetType().FullName, "internal_error", LastWorkerError ?? Diagnostic(error), "fixture_retained", directory))); return 1; }
            finally { FailurePoint = null; Active = false; }
        }
    }
    sealed class Request {
        public readonly Stream Stream; public string Method, Target; public long Length; public bool Started;
        public readonly Dictionary<string, string> Headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public Request(Stream stream) {
            Stream = stream; string first = Line(8192); string[] pieces = first.Split(' ');
            if (pieces.Length != 3 || pieces[2] != "HTTP/1.1" || !pieces[1].StartsWith("/", StringComparison.Ordinal)) throw new BridgeError("invalid_request", "Invalid request line.");
            Method = pieces[0]; Target = pieces[1]; int count = first.Length;
            while (true) { string line = Line(8192); count += line.Length; if (count > 16384) throw new BridgeError("invalid_request", "Request headers are too large."); if (line.Length == 0) break; int colon = line.IndexOf(':'); if (colon < 1) throw new BridgeError("invalid_request", "Invalid request header."); string name = line.Substring(0, colon); if (Headers.ContainsKey(name)) throw new BridgeError("invalid_request", "Duplicate request header."); Headers[name] = line.Substring(colon + 1).Trim(); }
            string length; if (Headers.ContainsKey("Transfer-Encoding")) throw new BridgeError("invalid_request", "Send a Content-Length for USB transfers.");
            if (Headers.TryGetValue("Content-Length", out length) && (!Int64.TryParse(length, NumberStyles.None, CultureInfo.InvariantCulture, out Length) || Length < 0)) throw new BridgeError("invalid_request", "Invalid Content-Length.");
        }
        string Line(int limit) { List<byte> bytes = new List<byte>(); int prior = -1; while (bytes.Count <= limit) { int value = Stream.ReadByte(); if (value < 0) throw new EndOfStreamException(); if (prior == 13 && value == 10) { bytes.RemoveAt(bytes.Count - 1); return Encoding.ASCII.GetString(bytes.ToArray()); } if (value == 10 || (prior == 13 && value != 10)) throw new BridgeError("invalid_request", "Invalid line ending."); bytes.Add((byte)value); prior = value; } throw new BridgeError("invalid_request", "Request line is too large."); }
        public byte[] Body(long max) { if (Length > max) throw new BridgeError("chunk_too_large", "Request body is too large."); byte[] result = new byte[(int)Length]; Disk.ReadExactly(Stream, result, 0, result.Length); return result; }
        public void Header(int status, string type, long length) { if (Started) return; Started = true; byte[] header = Encoding.ASCII.GetBytes("HTTP/1.1 " + status + (status == 200 ? " OK" : " Error") + "\r\nContent-Type: " + type + "\r\nContent-Length: " + length + "\r\nConnection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n\r\n"); Stream.Write(header, 0, header.Length); }
        public void Json(int status, object value) { byte[] body = Encoding.UTF8.GetBytes(J.Json(value)); Header(status, "application/json; charset=utf-8", body.Length); Stream.Write(body, 0, body.Length); }
        public Dictionary<string, object> Query() { Dictionary<string, object> result = new Dictionary<string, object>(); int mark = Target.IndexOf('?'); if (mark < 0) return result; foreach (string item in Target.Substring(mark + 1).Split('&')) { int equal = item.IndexOf('='); string key = Uri.UnescapeDataString(equal < 0 ? item : item.Substring(0, equal)); string value = Uri.UnescapeDataString(equal < 0 ? "" : item.Substring(equal + 1).Replace("+", " ")); if (result.ContainsKey(key)) throw new BridgeError("invalid_request", "Duplicate query key."); result[key] = value; } return result; }
    }
    static class Program {
        static readonly SemaphoreSlim Slots = new SemaphoreSlim(12);
        static Dictionary<string, object> config; static Dictionary<string, Disk> disks; static X509Certificate2 certificate; static string expectedAuth, peer;
        static string lifecyclePath, stopPath, instance, startedUtc; static int processId;
        static void WriteLifecycle(string phase) {
            J.Atomic(lifecyclePath, J.Obj("schema", 1, "instance", instance, "pid", processId, "started_utc", startedUtc,
                "phase", phase, "updated_utc", DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture)));
        }
        static bool StopRequested() {
            try {
                if (!File.Exists(stopPath) || (File.GetAttributes(stopPath) & FileAttributes.ReparsePoint) != 0 || new FileInfo(stopPath).Length > 4096) return false;
                Dictionary<string, object> request = J.Read<Dictionary<string, object>>(stopPath);
                return J.Num(request, "pid") == processId && J.Equal(J.Str(request, "started_utc"), startedUtc) && J.Equal(J.Str(request, "instance"), instance);
            } catch { return false; }
        }
        static void Drain() {
            try { WriteLifecycle("draining"); } catch { }
            // Receiving parts and synchronous operations own a request slot;
            // publication can continue after its RPC response, so wait for both.
            while (Slots.CurrentCount != 12 || disks.Values.Any(d => d.BackgroundBusy())) Thread.Sleep(100);
        }
        static X509Certificate2 LoadServerCertificate(Dictionary<string, object> configuration) {
            byte[] pfx = Convert.FromBase64String(J.Str(configuration, "tls_pfx_base64"));
            try {
                // Schannel performs TLS outside this process and cannot use an
                // EphemeralKeySet private key. Use a temporary, non-exportable
                // current-user key: no MachineKeySet, PersistKeySet or store add.
                // Disposing the certificate releases its temporary key file.
                X509Certificate2 result = new X509Certificate2(pfx, J.Str(configuration, "tls_pfx_password"), X509KeyStorageFlags.UserKeySet);
                if (!result.HasPrivateKey) { result.Dispose(); throw new BridgeError("unsafe_config", "USB server certificate has no private key."); }
                return result;
            } finally { Array.Clear(pfx, 0, pfx.Length); }
        }
        static void ReportTransportFailure(Exception error) {
            // Never log exception messages: they can contain paths or request data.
            List<object> causes = new List<object>();
            for (Exception current = error; current != null && causes.Count < 4; current = current.InnerException) {
                Win32Exception native = current as Win32Exception;
                causes.Add(J.Obj("type", current.GetType().FullName, "hresult", current.HResult.ToString("X8", CultureInfo.InvariantCulture), "native_code", native == null ? (object)null : native.NativeErrorCode));
            }
            try { Console.Error.WriteLine(J.Json(J.Obj("event", "usb_tls_or_headers_failed", "at", DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture), "causes", causes))); } catch { }
        }
        static Disk Select(Dictionary<string, object> query) { Disk disk; if (!disks.TryGetValue(J.Str(query, "disk"), out disk)) throw new BridgeError("volume_unknown", "This Windows disk is not shared."); if (!J.Equal(J.Str(query, "generation", J.Str(query, "gen")), disk.Generation)) throw new BridgeError("volume_changed", "Windows disk connection changed. Refresh the folder."); disk.Check(); return disk; }
        static void Serve(object state) {
            TcpClient client = (TcpClient)state; Request request = null; SslStream tls = null;
            try {
                client.ReceiveTimeout = 15000; client.SendTimeout = 120000; client.NoDelay = true;
                tls = new SslStream(client.GetStream(), false); {
                    tls.ReadTimeout = 15000; tls.WriteTimeout = 120000; tls.AuthenticateAsServer(certificate, false, SslProtocols.Tls12, false);
                    request = new Request(tls); string authorization;
                    if (!request.Headers.TryGetValue("Authorization", out authorization) || !J.Equal(authorization, expectedAuth)) { request.Json(401, J.Obj("ok", false, "error", J.Obj("code", "unauthorized", "message", "USB pairing credentials are required."))); return; }
                    tls.ReadTimeout = 120000; string route = request.Target.Split('?')[0]; Dictionary<string, object> query;
                    if (request.Method == "GET" && route == "/v1/volumes") { request.Json(200, J.Obj("ok", true, "host_id", J.Str(config, "host_id"), "host_label", J.Str(config, "host_label", Environment.MachineName), "volumes", disks.Values.Select(d => d.Descriptor()).ToArray())); }
                    else if (request.Method == "POST" && route == "/v1/rpc") { Dictionary<string, object> call = J.Map(J.Serializer().DeserializeObject(new UTF8Encoding(false, true).GetString(request.Body(1048576)))); Disk disk = Select(call); object result = disk.Rpc(J.Str(call, "method"), J.Map(J.Get(call, "args", J.Obj()))); request.Json(200, J.Obj("ok", true, "result", result)); }
                    else if (request.Method == "GET" && route == "/v1/file") { query = request.Query(); Select(query).SendFile(query, request); }
                    else if (request.Method == "PUT" && route == "/v1/append") { query = request.Query(); object result = Select(query).Append(query, request.Body(8388608)); request.Json(200, J.Obj("ok", true, "result", result)); }
                    else if (request.Method == "PUT" && route == "/v1/part") { query = request.Query(); object result = Select(query).PutPart(query, request.Stream, request.Length); request.Json(200, J.Obj("ok", true, "result", result)); }
                    else throw new BridgeError("not_found", "Unknown USB bridge route.");
                }
            } catch (Exception error) {
                if (request == null) ReportTransportFailure(error);
                if (request != null && !request.Started) {
                    BridgeError known = error as BridgeError; string code = known != null ? known.Code : (error is UnauthorizedAccessException || (error is Win32Exception && ((Win32Exception)error).NativeErrorCode == 5)) ? "access_denied" : (error is FileNotFoundException || error is DirectoryNotFoundException || (error is Win32Exception && (((Win32Exception)error).NativeErrorCode == 2 || ((Win32Exception)error).NativeErrorCode == 3))) ? "unavailable" : "storage_error";
                    string message = known != null ? known.Message : code == "access_denied" ? "Your Windows account cannot access this item." : code == "unavailable" ? "This Windows item is no longer available." : "Windows could not complete the request. Existing data was preserved.";
                    try { request.Json(code == "access_denied" ? 403 : 409, J.Obj("ok", false, "error", J.Obj("code", code, "message", message))); } catch { }
                }
            } finally {
                try { if (tls != null) tls.Dispose(); } catch { }
                finally { try { client.Close(); } finally { Slots.Release(); } }
            }
        }
        static int Main(string[] args) {
            try {
                AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false); AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
                WindowsPrincipal principal = new WindowsPrincipal(WindowsIdentity.GetCurrent()); if (principal.IsInRole(WindowsBuiltInRole.Administrator)) throw new BridgeError("unsafe_user", "Run the USB bridge as the ordinary signed-in user.");
                if (args.Length == 1 && args[0] == "--self-test") return SelfTest.Run();
                if (args.Length != 2 || args[0] != "--protected-config") throw new ArgumentException("Use --protected-config <DPAPI file>.");
                byte[] clear = ProtectedData.Unprotect(File.ReadAllBytes(args[1]), null, DataProtectionScope.CurrentUser);
                try { config = J.Map(J.Serializer().DeserializeObject(new UTF8Encoding(false, true).GetString(clear))); } finally { Array.Clear(clear, 0, clear.Length); }
                string hostId = J.Str(config, "host_id"); if (!Regex.IsMatch(hostId, "^[A-Za-z0-9._-]{1,128}$") || J.Num(config, "port", 28507) != 28507) throw new BridgeError("unsafe_config", "Invalid USB bridge configuration.");
                IPAddress local = IPAddress.Parse(J.Str(config, "usb_host_ipv4")); IPAddress remote = IPAddress.Parse(J.Str(config, "usb_kvm_ipv4"));
                if (local.AddressFamily != AddressFamily.InterNetwork || remote.AddressFamily != AddressFamily.InterNetwork || IPAddress.IsLoopback(local) || IPAddress.IsLoopback(remote) || local.Equals(IPAddress.Any) || remote.Equals(IPAddress.Any) || local.Equals(remote)) throw new BridgeError("unsafe_config", "A dedicated USB IPv4 link is required.");
                peer = remote.ToString(); string user = J.Str(config, "username"), password = J.Str(config, "password"); if (user.Length == 0 || user.Contains(":" ) || password.Length < 32) throw new BridgeError("unsafe_config", "Strong USB pairing credentials are required.");
                expectedAuth = "Basic " + Convert.ToBase64String(Encoding.UTF8.GetBytes(user + ":" + password));
                string stateDir = J.Str(config, "state_directory"); if (stateDir.Length == 0) throw new BridgeError("unsafe_config", "Private state directory is required."); J.PrivateDirectory(stateDir);
                string boot = J.Id(); disks = new Dictionary<string, Disk>();
                foreach (object raw in J.Arr(J.Get(config, "roots"))) { Disk disk = new Disk(config, J.Map(raw), boot); if (disks.ContainsKey(disk.Id)) throw new BridgeError("unsafe_config", "Duplicate disk root."); disks[disk.Id] = disk; }
                if (disks.Count == 0) throw new BridgeError("unsafe_config", "No Windows disks were explicitly approved.");
                bool created; using (Mutex mutex = new Mutex(true, "Local\\PortableKVMHost-" + J.Hash(hostId).Substring(0, 20), out created)) {
                    if (!created) return 0;
                    // Import only in the owning process. Parallel imports of the
                    // same PFX can share a temporary Windows key container.
                    try {
                        Process current = Process.GetCurrentProcess(); processId = current.Id; startedUtc = current.StartTime.ToUniversalTime().ToString("o", CultureInfo.InvariantCulture); current.Dispose();
                        instance = J.Id(); lifecyclePath = Path.Combine(stateDir, "bridge-lifecycle.json"); stopPath = Path.Combine(stateDir, "bridge-stop.request");
                        using (certificate = LoadServerCertificate(config)) {
                            TcpListener listener = new TcpListener(local, 28507);
                            try {
                                listener.Start(16);
                                foreach (Disk disk in disks.Values) disk.RecoverPending();
                                WriteLifecycle("running");
                                while (!StopRequested()) {
                                    if (!listener.Pending()) { Thread.Sleep(100); continue; }
                                    TcpClient client = listener.AcceptTcpClient();
                                    if (((IPEndPoint)client.Client.RemoteEndPoint).Address.ToString() != peer || !Slots.Wait(0)) { client.Close(); continue; }
                                    bool queued = false;
                                    try { queued = ThreadPool.QueueUserWorkItem(Serve, client); }
                                    finally { if (!queued) { try { client.Close(); } finally { Slots.Release(); } } }
                                }
                            } finally { listener.Stop(); Drain(); }
                        }
                    } finally { certificate = null; try { if (lifecyclePath != null) WriteLifecycle("stopped"); } catch { } mutex.ReleaseMutex(); }
                }
                return 0;
            } catch (Exception error) { Console.Error.WriteLine(error is BridgeError ? error.Message : "Portable KVM USB bridge could not start."); return 1; }
        }
    }
}
