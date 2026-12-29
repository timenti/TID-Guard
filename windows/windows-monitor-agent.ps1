[CmdletBinding()]
param(
    [ipaddress]$ListenAddress,
    [ipaddress]$KvmAddress,
    [ValidateRange(1024, 65535)][int]$Port = 8765,
    [string]$OutputDevicePath = $env:NANOKVM_OUTPUT_DEVICE_PATH,
    [switch]$VerifyCapture
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class NanoMonitorDpi {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(System.IntPtr context);
}
public static class NanoMonitorMouse {
    [StructLayout(LayoutKind.Sequential)]
    struct MouseInput {
        public int dx, dy;
        public uint data, flags, time;
        public System.UIntPtr extra;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Input {
        public uint type;
        public MouseInput mouse;
    }

    [DllImport("user32.dll", SetLastError = true)]
    static extern uint SendInput(uint count, Input[] input, int size);

    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetCursorPos(int x, int y);

    [StructLayout(LayoutKind.Sequential)]
    struct Point { public int x, y; }
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")]
    static extern int GetSystemMetrics(int index);
    public static string PositionFailure { get; private set; }

    static int held;

    static int Map(int origin, int size, int normalized) {
        return origin + (int)(((long)(size - 1) * normalized + 32767) / 65535);
    }

    static void Send(uint flags, int data) {
        var input = new Input { mouse = new MouseInput { flags = flags, data = unchecked((uint)data) } };
        if (SendInput(1, new[] { input }, Marshal.SizeOf(typeof(Input))) != 1)
            throw new System.InvalidOperationException("Windows rejected mouse input");
    }

    static void SetButtons(int buttons) {
        var down = new uint[] { 0x0002, 0x0008, 0x0020, 0x0080, 0x0080 };
        var up = new uint[] { 0x0004, 0x0010, 0x0040, 0x0100, 0x0100 };
        for (int i = 0; i < down.Length; i++) {
            int mask = 1 << i;
            if ((held & mask) == (buttons & mask)) continue;
            Send((buttons & mask) != 0 ? down[i] : up[i], i >= 3 ? i-2 : 0);
            held ^= mask;
        }
    }

    public static bool HasButtons() { return held != 0; }

    public static void Release() { SetButtons(0); }

    // SendInput addresses the entire virtual desktop, including negative origins.
    // Aim at the centre of the pixel's interval, including on rotated displays.
    static int Axis(int pixel, int origin, int size) {
        long offset = (long)pixel - origin;
        if (size <= 0 || size > 65536 || offset < 0 || offset >= size)
            throw new System.ArgumentOutOfRangeException("pixel");
        return (int)((offset * 65536 + 32768) / size);
    }

    static bool MoveOnce(int x, int y) {
        int dx = Axis(x, GetSystemMetrics(76), GetSystemMetrics(78));
        int dy = Axis(y, GetSystemMetrics(77), GetSystemMetrics(79));
        // MOVE | VIRTUALDESK | ABSOLUTE. No buttons, no fallback on rejection.
        var input = new Input { mouse = new MouseInput { dx = dx, dy = dy, flags = 0xC001 } };
        return SendInput(1, new[] { input }, Marshal.SizeOf(typeof(Input))) == 1;
    }

    public static void Report(int left, int top, int width, int height, int x, int y, int buttons, int scrollX, int scrollY, bool verify) {
        PositionFailure = null;
        int targetX = Map(left, width, x), targetY = Map(top, height, y);
        Point actual;
        bool move = held == 0 && buttons == 0 && scrollX == 0 && scrollY == 0;
        bool positioned = move ? MoveOnce(targetX, targetY) : SetCursorPos(targetX, targetY);
        if (!positioned)
            PositionFailure = Marshal.GetLastWin32Error() == 5 ? "position-denied" : "position-failed";
        else if (verify || move) {
            // Read only. Windows can queue the move behind other input.
            for (int attempt = 0; ; attempt++) {
                if (!GetCursorPos(out actual)) { PositionFailure = "position-unverified"; break; }
                if (actual.x == targetX && actual.y == targetY) break;
                if (attempt == 4) { PositionFailure = "position-changed"; break; }
                System.Threading.Thread.Sleep(4);
            }
        }
        if (PositionFailure != null) {
            Release();
            throw new System.InvalidOperationException("Windows rejected cursor positioning");
        }
        SetButtons(buttons);
        if (scrollY != 0) Send(0x0800, scrollY * 120);
        if (scrollX != 0) Send(0x1000, scrollX * 120);
    }

    public static bool TestGeometry() {
        return Map(-1920, 1920, 0) == -1920 &&
               Map(-1920, 1920, 65535) == -1 &&
               Map(0, 1920, 65535) == 1919 &&
               Map(1920, 2560, 0) == 1920 &&
               Map(-1080, 1080, 65535) == -1 &&
               Axis(-1080, -1080, 3000) * 3000 / 65536 == 0 &&
               Axis(1919, -1080, 3000) * 3000 / 65536 == 2999 &&
               Axis(0, -441, 1920) * 1920 / 65536 == 441;
    }
}
'@
[void][NanoMonitorDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))

$script:projection = $null
$script:monitorMode = $null
$script:projectionBounds = @{}
$script:inventory = $null
$script:inventorySignature = ''
$script:cloneCheck = @{key='';since=0L;attempted=$false}
$script:plugClock = [Diagnostics.Stopwatch]::StartNew()
$script:inventoryRevision = [guid]::NewGuid().ToString('N')

. (Join-Path $PSScriptRoot 'MonitorInventory.ps1')

$script:selectionPath=Join-Path $PSScriptRoot 'TID-Selection.json'
$script:hostId=''
$script:limited=$false
function Get-TidScreens {
    $screens=@([Windows.Forms.Screen]::AllScreens)
    if (!$script:limited) {return $screens}
    foreach($screen in $screens) {
        foreach ($entry in $script:inventory.Entries) {
            if ($entry.Bounds.Equals($screen.Bounds)) {$screen;break}
        }
    }
}
$script:mirrorFailure=''
function Update-ProjectionInventory([string]$RequestedDisplay='') {
    $layout = [NanoKvmDisplayLayout]::Read()
    $displays = @([NanoKvmDisplayLayout]::Screens($layout))
    $preferred = Get-KvmPreferredPath $OutputDevicePath
    $pref=$null
    $script:limited=[IO.File]::Exists($script:selectionPath)
    $script:hostId=''
    if ($script:limited) {
        try {
            $pref=[IO.File]::ReadAllText($script:selectionPath) | ConvertFrom-Json -ErrorAction Stop
            if ($pref.schema -ne 1 -or $pref.monitors -isnot [array]) {throw 'Bad monitor preferences'}
            if ($pref.PSObject.Properties['host_id'] -and $pref.host_id -cmatch '^[a-f0-9]{32}$') {$script:hostId=$pref.host_id}
        } catch {$pref=@{monitors=@()}}
    }
    $mirror=$pref -and $pref.mirror -eq $true
    $clone = Get-KvmVerifiedClone $displays $preferred
    $key = if ($clone) { $clone.Key } else { '' }
    if ($clone -or $mirror) {
        if ([TidConsole]::State() -ne 'unlocked') {return}
        $setupLock=$null
        if ([Threading.Mutex]::TryOpenExisting('Local\TID-Startup-Display',[ref]$setupLock)) {
            $setupLock.Dispose()
            $script:cloneCheck.key=''
            return
        }
    }
    if (!$mirror -and (Test-KvmExtendOnce $script:cloneCheck $key $script:plugClock.ElapsedMilliseconds)) {
        if (Get-NetIPAddress -IPAddress $ListenAddress.IPAddressToString -AddressState Preferred -ErrorAction SilentlyContinue) {
            # Use only the current hardware, never restore an old PC's saved layout.
            try {
                $fresh = Join-Path $env:TEMP ([guid]::NewGuid().ToString() + '.json')
                $latest=@([NanoKvmDisplayLayout]::Screens([NanoKvmDisplayLayout]::Read()))
                $verify=Get-KvmVerifiedClone $latest $preferred
                if (!$verify -or $verify.Key -ne $key -or $verify.Output -ne $clone.Output) {return}
                $startup=Join-Path $env:LOCALAPPDATA 'Timenti\NanoKVM\startup-hdmi.txt'
                [NanoKvmDisplayLayout]::KeepStartupMirror=([IO.File]::Exists($startup) -and
                    [IO.File]::ReadAllText($startup).Trim() -eq $clone.Output)
                [NanoKvmDisplayLayout]::VerifiedOutput=$clone.Output
                if ([NanoKvmDisplayLayout]::KeepStartupMirror -and ![NanoKvmDisplayLayout]::MirrorsPrimary($latest)) {
                    $primary=@($latest|Where-Object {$_.IsPrimary -and $_.DevicePath -ne $clone.Output})
                    if ($primary.Count -ne 1) {throw 'No primary display'}
                    $null=[NanoKvmDisplayLayout]::Mirror($clone.Output,$primary[0].DevicePath)
                }
                & (Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1') -Action Extend -SnapshotPath $fresh
            } catch { Write-Warning 'Windows kept the HDMI clone. Direct HDMI remains available.' }
            finally { [NanoKvmDisplayLayout]::VerifiedOutput=$null; [NanoKvmDisplayLayout]::KeepStartupMirror=$false }
            $layout = [NanoKvmDisplayLayout]::Read()
            $displays = @([NanoKvmDisplayLayout]::Screens($layout))
        } else { $script:cloneCheck.key = '' }
    }
    $currentMode=$null
    if ($mirror) {
        $script:cloneCheck.key=''
        $physical=Get-NanoKvmInventory $layout $displays ([Windows.Forms.Screen]::AllScreens) $preferred -Physical
        $output=@($physical.Entries|Where-Object Hdmi)
        $available=@($physical.Entries|Where-Object {!$_.Hdmi -and !$_.Identity.Contains('|') -and (Get-TidDisplayId $_.Identity) -in $pref.monitors})
        $current=$available|Where-Object Mirrored|Select-Object -First 1
        $target=$current
        if ($RequestedDisplay) {
            $target=$available|Where-Object Identity -eq $RequestedDisplay|Select-Object -First 1
            if (!$target) {throw 'Display changed'}
        } elseif (!$target) {
            $target=$available|Where-Object {$_.Bounds.X -eq 0 -and $_.Bounds.Y -eq 0}|Select-Object -First 1
            if (!$target -and $available.Count) {$target=$available[0]}
        }
        if ($target -and !$target.Mirrored -and $output.Count -eq 1) {
            $attempt=$output[0].Identity+'|'+$target.Identity+'|'+$key
            if (($RequestedDisplay -or $attempt -ne $script:mirrorFailure) -and
                (Get-NetIPAddress -IPAddress $ListenAddress.IPAddressToString -AddressState Preferred -ErrorAction SilentlyContinue)) {
                [NanoMonitorMouse]::Release()
                if ($script:projection) { $script:projection.Dispose(); $script:projection=$null }
                try {
                    $null=[NanoKvmDisplayLayout]::Mirror($output[0].Identity,$target.Identity)
                    $current=$target
                    $script:mirrorFailure=''
                } catch {
                    $script:mirrorFailure=$attempt
                    if ($RequestedDisplay) {throw}
                }
            }
        } elseif ($current) { $script:mirrorFailure='' }
        $inventory=[pscustomobject]@{Entries=@();Reason='hdmi_unidentified'}
        if ($current) {
            foreach ($item in $available) {
                $item.Id=1+$inventory.Entries.Count
                if ($item.Identity -eq $current.Identity) { $currentMode=$item.Id }
                $inventory.Entries+=$item
            }
            $inventory.Reason='mirrored'
        }
    } else {
        $script:mirrorFailure=''
        $inventory = Get-NanoKvmInventory $layout $displays ([Windows.Forms.Screen]::AllScreens) $preferred
        if ($pref) {$inventory=Select-TidDisplays $inventory $pref}
    }
    $signature = ConvertTo-Json -Compress -Depth 6 $inventory
    if ($mirror) {
        # A different clone source is a mode change, not a new list of monitors.
        $signature='mirror:'+(ConvertTo-Json -Compress -Depth 6 -InputObject @($inventory.Entries|Select-Object Id,Name,Identity,Bounds,Rotation) -ErrorAction Stop)
        $script:monitorMode=$currentMode
    }
    if ($signature -eq $script:inventorySignature) { return }
    [NanoMonitorMouse]::Release()
    if ($script:projection) { $script:projection.Dispose(); $script:projection = $null }
    $script:inventory = $inventory
    $script:projectionBounds = @{}
    $script:monitorMode = $currentMode
    $script:inventoryRevision = [guid]::NewGuid().ToString('N')
    $script:inventorySignature = $signature
    foreach ($entry in $inventory.Entries) {
        $script:projectionBounds[$entry.Id] = $entry.Bounds
        if ($entry.Hdmi) { $script:monitorMode = $entry.Id }
    }
}

function Get-ProjectionReport {
    $outputs = @(
        foreach ($entry in $script:inventory.Entries) {
            @{ id=$entry.Id; name=$entry.Name.Substring(0,[Math]::Min(120,$entry.Name.Length)); hdmi=$entry.Hdmi }
        }
    )
    $report = @{mode=$script:monitorMode; revision=$script:inventoryRevision; monitors=$outputs; reason=$script:inventory.Reason}
    if ($report.reason -eq 'mirrored') {
        $active = $script:inventory.Entries | Where-Object Id -eq $script:monitorMode | Select-Object -First 1
        $report.rotation = [int]$active.Rotation
    } elseif ($report.reason -eq 'ready' -and $script:monitorMode) {
        $active = $script:inventory.Entries | Where-Object Id -eq $script:monitorMode | Select-Object -First 1
        $hdmi = $script:inventory.Entries | Where-Object Hdmi | Select-Object -First 1
        if ($active -and !$active.Hdmi -and $hdmi -and
            ($active.Bounds.Width * $hdmi.Bounds.Height -ne $active.Bounds.Height * $hdmi.Bounds.Width)) {
            $report.projection = @($active.Bounds.Width, $active.Bounds.Height)
        }
    }
    return $report
}

function Initialize-Projection {
    $topology = Join-Path $PSScriptRoot 'NanoKVM-DisplayTopology.ps1'
    & $topology -Action LoadTypes
    Add-Type -Path (Join-Path $PSScriptRoot 'NanoKVM-Projector.cs') -ReferencedAssemblies System.Windows.Forms.dll,System.Drawing.dll
    # The driver may still be enumerating targets at logon. Keep the existing
    # inventory loop alive, without replaying a display change on failure.
    try { Update-ProjectionInventory }
    catch { Write-Warning 'Display inventory unavailable at logon. Waiting for the next inventory refresh.' }
}

function Invoke-TopologyMode([int]$Mode, [string]$Revision) {
    if ([TidConsole]::State() -ne 'unlocked') {throw 'Console unavailable'}
    Update-ProjectionInventory
    if ($Revision -and $Revision -cne $script:inventoryRevision) { return Get-ProjectionReport }
    $entry = $script:inventory.Entries | Where-Object Id -eq $Mode | Select-Object -First 1
    if (!$entry) { return Get-ProjectionReport }
    if ($Mode -eq $script:monitorMode) { return Get-ProjectionReport }
    [NanoMonitorMouse]::Release()
    if ($script:inventory.Reason -eq 'mirrored') {
        Update-ProjectionInventory $entry.Identity
        return Get-ProjectionReport
    }
    if ($entry.Hdmi) {
        if ($script:projection) { $script:projection.Hide() }
    } else {
        if (!$script:projection) {
            $destination = $script:inventory.Entries | Where-Object Hdmi | Select-Object -First 1
            $script:projection = [NanoKvmProjector]::new($destination.Bounds)
        }
        $script:projection.Show($entry.Bounds)
    }
    $script:monitorMode = $Mode
    return Get-ProjectionReport
}


function Find-Monitor($Screens, [int]$Id) {
    $Screens | Where-Object { $_.DeviceName -match ('DISPLAY{0}$' -f $Id) } | Select-Object -First 1
}

function Read-MonitorJson($request) {
    # Only called after authentication and route-specific length validation.
    # A slow USB client must not block button release and inventory forever.
    $length=[int]$request.ContentLength64
    if ($length -lt 2 -or $length -gt 1024) {throw 'Invalid length'}
    $buffer=[byte[]]::new($length)
    $clock=[Diagnostics.Stopwatch]::StartNew()
    $offset=0
    while ($offset -lt $length) {
        $left=700-$clock.ElapsedMilliseconds
        if ($left -le 0) {throw 'USB read deadline'}
        $read=$request.InputStream.ReadAsync($buffer,$offset,($length-$offset))
        if (!$read.Wait([int]$left)) {throw 'USB read deadline'}
        if ($read.Result -le 0) {throw 'Truncated USB request'}
        $offset+=$read.Result
    }
    [Text.UTF8Encoding]::new($false,$true).GetString($buffer) | ConvertFrom-Json -ErrorAction Stop
}

function Invoke-MonitorInput($request,$replyHeaders=$null,[bool]$verify=$false) {
    if ($request.ContentLength64 -lt 2 -or $request.ContentLength64 -gt 1024) { return 400 }
    if ($request.ContentType -notmatch '^application/json(?:;|$)') { return 415 }
    try { $command = Read-MonitorJson $request }
    catch { [NanoMonitorMouse]::Release(); return 400 }
    if (!$command) { return 400 }
    if ($command.PSObject.Properties['release'] -and $command.release -is [bool] -and $command.release -and @($command.PSObject.Properties).Count -eq 1) {
        [NanoMonitorMouse]::Release()
        return 200
    }
    if ([TidConsole]::State() -ne 'unlocked') { [NanoMonitorMouse]::Release(); return 409 }
    $keys = @('monitor','x','y','buttons','wheelX','wheelY')
    if (@($command.PSObject.Properties).Count -ne $keys.Count) { return 400 }
    foreach ($key in $keys) {
        if ($command.$key -isnot [int] -and $command.$key -isnot [long]) { return 400 }
    }
    if ($command.monitor -lt 1 -or $command.monitor -gt 999 -or
        $command.x -lt 0 -or $command.x -gt 65535 -or $command.y -lt 0 -or $command.y -gt 65535 -or
        $command.buttons -lt 0 -or $command.buttons -gt 31 -or
        $command.wheelX -lt -4 -or $command.wheelX -gt 4 -or $command.wheelY -lt -4 -or $command.wheelY -gt 4) {
        return 400
    }
    if ($command.monitor -eq 999) {
        if ($null -eq $script:monitorMode) { return 404 }
        $bounds = $script:projectionBounds[$script:monitorMode]
    } else {
    $screen = Find-Monitor @(Get-TidScreens) $command.monitor
    if (!$screen) {
        [NanoMonitorMouse]::Release()
        return 404
    }
    $bounds = $screen.Bounds
    }
    if (!$bounds -or $bounds.Width -le 0 -or $bounds.Height -le 0) {
        [NanoMonitorMouse]::Release()
        return 404
    }
    try {
        [NanoMonitorMouse]::Report($bounds.Left,$bounds.Top,$bounds.Width,$bounds.Height,
            $command.x,$command.y,$command.buttons,$command.wheelX,$command.wheelY,$verify)
    } catch {
        # Only a fixed classification may leave the agent. No exception, coordinates or user data.
        $reason=[NanoMonitorMouse]::PositionFailure
        if ($null -ne $replyHeaders -and $reason -in @('position-denied','position-failed','position-unverified','position-changed')) {
            $replyHeaders['X-TID-Pointer']=$reason
        }
        return 503
    }
    return 200
}

function Get-ScreenJpeg($screen) {
    $bounds = $screen.Bounds
    $bitmap = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try { $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size) }
        finally { $graphics.Dispose() }
        $scale = [Math]::Min(1.0, [Math]::Min(1600 / $bounds.Width, 1000 / $bounds.Height))
        $frame = [Drawing.Bitmap]::new($bitmap, [Drawing.Size]::new(
            [Math]::Max(1, [int]($bounds.Width * $scale)),
            [Math]::Max(1, [int]($bounds.Height * $scale))))
        try {
            $encoded = [IO.MemoryStream]::new()
            try {
                $frame.Save($encoded, [Drawing.Imaging.ImageFormat]::Jpeg)
                $bytes = $encoded.ToArray()
            } finally { $encoded.Dispose() }
        } finally { $frame.Dispose() }
    } finally { $bitmap.Dispose() }
    return ,$bytes
}

if ($VerifyCapture) {
    if (![NanoMonitorMouse]::TestGeometry()) { throw 'Monitor coordinate mapping failed.' }
    $screens = @([Windows.Forms.Screen]::AllScreens)
    if (!$screens.Length) { throw 'No displays found in the interactive session.' }
    foreach ($screen in $screens) {
        $jpeg = Get-ScreenJpeg $screen
        if ($jpeg.Length -lt 3 -or $jpeg[0] -ne 255 -or $jpeg[1] -ne 216) { throw 'Invalid JPEG.' }
        [pscustomobject]@{ DeviceName = $screen.DeviceName; Width = $screen.Bounds.Width; Height = $screen.Bounds.Height; JpegBytes = $jpeg.Length }
    }
    return
}

$token = $env:NANOKVM_MONITOR_AGENT_TOKEN
if ($token -cnotmatch '^[A-Za-z0-9_-]{32,128}$') { throw 'Set NANOKVM_MONITOR_AGENT_TOKEN.' }
if (!$ListenAddress -or !$KvmAddress) { throw 'ListenAddress and KvmAddress are required.' }
foreach ($address in @($ListenAddress, $KvmAddress)) {
    if ($address.AddressFamily -ne 'InterNetwork' -or
        $address.IPAddressToString -notmatch '^(169\.254\.|192\.168\.|10\.|172\.(1[6-9]|2[0-9]|3[01])\.)') {
        throw 'Use the private IPv4 addresses of the directly connected USB network.'
    }
}
$listener = [Net.HttpListener]::new()
$listener.Prefixes.Add(('http://{0}:{1}/' -f $ListenAddress,$Port))
Initialize-Projection
$listener.Start()
try {
    $pending = $listener.BeginGetContext($null, $null)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $lastInput = 0L
    $lastInventory = 0L
    while ($listener.IsListening) {
        if ([NanoMonitorMouse]::HasButtons() -and $clock.ElapsedMilliseconds - $lastInput -ge 1800) {
            try { [NanoMonitorMouse]::Release() } catch {}
        }
        [Windows.Forms.Application]::DoEvents()
        if ($clock.ElapsedMilliseconds - $lastInventory -ge 1800) {
            $lastInventory = $clock.ElapsedMilliseconds
            try { Update-ProjectionInventory } catch {}
        }
        if (!$pending.AsyncWaitHandle.WaitOne(8)) { continue }
        $context = $listener.EndGetContext($pending)
        $pending.AsyncWaitHandle.Close()
        $pending = $listener.BeginGetContext($null, $null)
        $request = $context.Request
        $response = $context.Response
        try {
            $response.Headers['Cache-Control'] = 'no-store'
            if ($request.RemoteEndPoint.Address.Equals($KvmAddress) -and $request.HttpMethod -eq 'GET' -and
                $request.Url.AbsolutePath -eq '/tid-host' -and $script:hostId) {
                $nonce=$request.Headers['X-TID-Challenge']
                if ($nonce -cnotmatch '^[a-f0-9]{48}$') {$response.StatusCode=400;continue}
                $mac=[Security.Cryptography.HMACSHA256]::new([Text.Encoding]::ASCII.GetBytes($token))
                try {
                    $proof=$mac.ComputeHash([Text.Encoding]::ASCII.GetBytes($script:hostId+':'+$nonce))
                    $response.Headers['X-TID-Proof']=[BitConverter]::ToString($proof).Replace('-','').ToLowerInvariant()
                }finally{$mac.Dispose()}
                $reply=[Text.Encoding]::ASCII.GetBytes($script:hostId)
                $response.ContentLength64=$reply.Length
                $response.OutputStream.Write($reply,0,$reply.Length)
                continue
            }
            if (!$request.RemoteEndPoint.Address.Equals($KvmAddress) -or
                $request.Headers['Authorization'] -cne "Bearer $token") {
                $response.StatusCode = 403
                continue
            }
            if ($request.Url.AbsolutePath -eq '/topology' -and !$request.Url.Query) {
                try {
                    switch ($request.HttpMethod) {
                        'GET' { Update-ProjectionInventory; $report = Get-ProjectionReport }
                        'POST' {
                            if ($request.ContentLength64 -lt 2 -or $request.ContentLength64 -gt 128 -or
                                $request.ContentType -notmatch '^application/json(?:;|$)') {
                                $response.StatusCode = 400
                                continue
                            }
                            try { $event = Read-MonitorJson $request }
                            catch { [NanoMonitorMouse]::Release(); $response.StatusCode=400; continue }
                            if (!$event -or ($event.mode -isnot [int] -and $event.mode -isnot [long]) -or $event.mode -lt 1 -or $event.mode -gt 64 -or
                                @($event.PSObject.Properties | Where-Object Name -NotIn 'mode','revision').Count -ne 0 -or
                                ($event.revision -and $event.revision -cnotmatch '^[a-f0-9]{32}$')) {
                                $response.StatusCode = 400
                                continue
                            }
                            $report = Invoke-TopologyMode $event.mode $event.revision
                        }
                        default { $response.StatusCode = 405; continue }
                    }
                    $response.ContentType = 'application/json'
                    $reply = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress -InputObject $report))
                    $response.ContentLength64 = $reply.Length
                    $response.OutputStream.Write($reply,0,$reply.Length)
                } catch {
                    $response.StatusCode = 503
                }
                continue
            }
            if ($request.Url.AbsolutePath -eq '/input' -and $request.HttpMethod -eq 'POST') {
                $response.StatusCode = Invoke-MonitorInput $request $response.Headers ($request.Headers['X-TID-Verify-Pointer'] -ceq '1')
                if ($response.StatusCode -eq 200) {
                    $lastInput = $clock.ElapsedMilliseconds
                    $response.ContentType = 'application/json'
                    $reply = [Text.Encoding]::UTF8.GetBytes('{"ok":true}')
                    $response.ContentLength64 = $reply.Length
                    $response.OutputStream.Write($reply, 0, $reply.Length)
                }
                continue
            }
            if ($request.HttpMethod -ne 'GET') {
                $response.StatusCode = 405
                continue
            }
            if ($request.Url.AbsolutePath -eq '/console' -and !$request.Url.Query) {
                $response.ContentType = 'application/json'
                $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress -InputObject @{state=[TidConsole]::State()}))
            } elseif ($request.Url.AbsolutePath -eq '/list') {
                $screens = @(Get-TidScreens | Sort-Object DeviceName)
                $monitors = @(
                    foreach ($screen in $screens) {
                        $number = [regex]::Match($screen.DeviceName, '\d+$').Value
                        if (!$number) { continue }
                        @{ id = [int]$number; width = $screen.Bounds.Width; height = $screen.Bounds.Height }
                    }
                )
                $response.ContentType = 'application/json'
                $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress -InputObject $monitors))
            } elseif ($request.Url.AbsolutePath -eq '/frame') {
                if ([TidConsole]::State() -ne 'unlocked') { $response.StatusCode = 409; continue }
                $index = 0
                $screen = $null
                if ([int]::TryParse($request.QueryString['monitor'], [ref]$index) -and $index -gt 0) {
                    $screen = Get-TidScreens | Where-Object { $_.DeviceName -match ('DISPLAY{0}$' -f $index) } | Select-Object -First 1
                }
                if (!$screen) { $response.StatusCode = 404; continue }
                $bytes = Get-ScreenJpeg $screen
                if ([TidConsole]::State() -ne 'unlocked') { $response.StatusCode = 409; continue }
                $response.ContentType = 'image/jpeg'
            } else {
                $response.StatusCode = 404
                continue
            }
            $response.ContentLength64 = $bytes.Length
            $response.OutputStream.Write($bytes, 0, $bytes.Length)
        } catch {
            try { $response.StatusCode = 503 } catch {}
        } finally {
            try {
                if ($request.HttpMethod -eq 'POST' -and $response.StatusCode -ne 200) {
                    $response.KeepAlive=$false
                }
                $response.Close()
            } catch {
                try { $response.Abort() } catch {}
                try { [NanoMonitorMouse]::Release() } catch {}
            }
        }
    }
} finally {
    try { [NanoMonitorMouse]::Release() } finally {
        if ($script:projection) { $script:projection.Dispose() }
        $listener.Close()
    }
}
