# Shared by the legacy agent and current installer. Never infer the output by
# monitor number, size, layout, or a generic monitor name.
function Get-KvmEdidHash([string]$DevicePath) {
    if ($DevicePath -notmatch 'DISPLAY#([A-Z0-9]{7})#([A-Z0-9&_.-]+)#') {return ''}
    $key='SYSTEM\CurrentControlSet\Enum\DISPLAY\'+$Matches[1]+'\'+$Matches[2]+'\Device Parameters'
    $reg=$null
    try {
        $reg=[Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($key)
        if (!$reg) {return ''}
        $b=$reg.GetValue('EDID')
        if ($b -isnot [byte[]] -or $b.Length -lt 128 -or
            [BitConverter]::ToString($b,0,8) -ne '00-FF-FF-FF-FF-FF-FF-00') { return '' }
        # The base block is available even when a GPU skips extension blocks.
        $alg=[Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($alg.ComputeHash($b,0,128)).Replace('-','') }
        finally { $alg.Dispose() }
    } catch {return ''} finally {if ($reg) {$reg.Dispose()}}
}

function Resolve-KvmOutput($Displays,[string]$OutputDevicePath,[string]$KnownEdid='') {
    $direct=@($Displays|Where-Object { $_.IsNanoKvm -or $_.DevicePath -match 'DISPLAY#SPD330[35]#' })
    $chosen=@($Displays|Where-Object {$OutputDevicePath -and $_.DevicePath -eq $OutputDevicePath})
    if ($chosen.Count) {return $chosen}
    if ($KnownEdid -match '^[A-F0-9]{64}$') {
        foreach($display in $Displays) {
            if ($display -notin $direct -and $display.DevicePath -and
                (Get-KvmEdidHash $display.DevicePath) -eq $KnownEdid) {$direct+=$display}
        }
    }
    return $direct
}

function Get-KvmCloneKey($Displays) {
    $hdmi = @($Displays | Where-Object IsNanoKvm)
    if ($hdmi.Count -ne 1) { return '' }
    $others = @($Displays | Where-Object { !$_.IsNanoKvm })
    if (!($others | Where-Object DesktopSource -eq $hdmi[0].DesktopSource)) { return '' }
    # Never split an intentional clone between physical displays.
    if (@($others | Group-Object DesktopSource | Where-Object Count -gt 1).Count) { return '' }
    return (($Displays | ForEach-Object { $_.DevicePath + '=' + $_.DesktopSource } | Sort-Object) -join '|')
}

function Get-KvmPreferredPath([string]$DefaultPath) {
    if ($PSScriptRoot) {
        $selection=Join-Path $PSScriptRoot 'hdmi-output.txt'
        if ([IO.File]::Exists($selection)) {return [IO.File]::ReadAllText($selection).Trim()}
    }
    return $DefaultPath
}

function Get-KvmVerifiedClone($Displays,[string]$OutputDevicePath) {
    $match=@(Resolve-KvmOutput $Displays $OutputDevicePath)
    if ($match.Count -ne 1 -or !$match[0].DevicePath) {return}
    if (@($Displays | Where-Object { $_.IsNanoKvm -and $_.DevicePath -ne $match[0].DevicePath }).Count) {return}
    $copy=@(foreach($d in $Displays) {
        [pscustomobject]@{DevicePath=$d.DevicePath;DesktopSource=$d.DesktopSource;IsNanoKvm=$d.DevicePath -eq $match[0].DevicePath}
    })
    $key=Get-KvmCloneKey $copy
    if ($key) {return [pscustomobject]@{Key=$key;Output=$match[0].DevicePath}}
}

function Test-KvmExtendOnce($State, [string]$Key, [long]$Now) {
    if ($State.key -ne $Key) {
        $State.key = $Key
        $State.since = $Now
        $State.attempted = $false
        return $false
    }
    if (!$Key -or $State.attempted -or ($Now - $State.since) -lt 2500) { return $false }
    $State.attempted = $true
    return $true
}

function Get-NanoKvmInventory($Layout, $Displays, $WindowsScreens, [string]$OutputDevicePath, [switch]$Physical) {
    # A connector change can invalidate the saved path. Never guess by display number.
    if (!$OutputDevicePath) {$OutputDevicePath=Get-KvmPreferredPath ''}
    $paths = @(Resolve-KvmOutput $Displays $OutputDevicePath)
    if ($paths.Count -ne 1) {
        return [pscustomobject]@{ Entries=@(); Reason='hdmi_unidentified' }
    }

    $targets = for ($index = 0; $index -lt $Displays.Count; $index++) {
        $display = $Displays[$index]
        $modeIndex = $Layout.Paths[$index].source.mode
        if ($null -eq $modeIndex -or $modeIndex -lt 0 -or $modeIndex -ge $Layout.Modes.Count) { continue }
        $source = $Layout.Modes[$modeIndex]
        if ($source.type -ne 1) { continue }
        $rotation = 0
        $path = $Layout.Paths[$index]
        if ($path -isnot [Collections.IDictionary] -or $path.Contains('target')) {
            $turn = [int]$path.target.rotation
            if ($turn -in 1,2,3,4) { $rotation = 90 * ($turn - 1) }
        }
        # Use the same live QueryDisplayConfig snapshot for identity and geometry.
        # WinForms can keep a stale screen list in a long-lived background agent.
        if ($source.sourceWidth -gt 0 -and $source.sourceHeight -gt 0) {
            $w, $h = [int]$source.sourceWidth, [int]$source.sourceHeight
            if ($rotation -in 90,270) { $w, $h = $h, $w }
            $bounds = [System.Drawing.Rectangle]::new([int]$source.sourceX, [int]$source.sourceY, $w, $h)
        } else {
            $screen = $WindowsScreens | Where-Object {
                $_.Bounds.Left -eq $source.sourceX -and $_.Bounds.Top -eq $source.sourceY
            } | Select-Object -First 1
            if (!$screen) { continue }
            $bounds = $screen.Bounds
        }
        [pscustomobject]@{
            Source = $display.DesktopSource
            Path = $display.DevicePath
            Name = $display.Name
            Bounds = $bounds
            Rotation = $rotation
            Hdmi = [object]::ReferenceEquals($display, $paths[0])
        }
    }
    $hdmi = $targets | Where-Object Hdmi | Select-Object -First 1
    if (!$hdmi) { return [pscustomobject]@{ Entries=@(); Reason='hdmi_unidentified' } }
    $shared = @($targets | Where-Object { !$_.Hdmi -and $_.Source -eq $hdmi.Source })
    $reason = if ($shared.Count -gt 0) { 'hdmi_duplicated' } else { 'ready' }
    $entries = @()
    if ($reason -eq 'ready' -or $Physical) {
        $desktops = @($targets | Where-Object { !$_.Hdmi } | Group-Object Source |
            ForEach-Object {
                $first = $_.Group[0]
                $names = @($_.Group.Name | Where-Object { $_ -and $_.Trim() } | Sort-Object -Unique)
                $ids = @($_.Group.Path | Sort-Object)
                [pscustomobject]@{ Name=$names -join ' / '; Bounds=$first.Bounds; Rotation=$first.Rotation; Identity=$ids -join '|' }
            } | Sort-Object { $_.Bounds.Left }, { $_.Bounds.Top }, Identity)
        foreach ($desktop in $desktops) {
            $number = $entries.Count + 1
            $name = if ($desktop.Name) { $desktop.Name } else { ('Desktop {0}' -f $number) }
            $item=[pscustomobject]@{ Id=$number; Name=$name; Bounds=$desktop.Bounds; Rotation=$desktop.Rotation; Identity=$desktop.Identity; Hdmi=$false }
            if ($Physical) {
                $item|Add-Member -NotePropertyName Mirrored -NotePropertyValue ($desktop.Bounds.Equals($hdmi.Bounds) -and $desktop.Rotation -eq $hdmi.Rotation -and $shared.Count -eq 1 -and $desktop.Identity -eq $shared[0].Path)
            }
            $entries += $item
        }
    }
    # In extended mode the HDMI source has no clones. StrictMode rejects
    # reading .Name on an empty array in the TID Host process.
    $label = (@($shared | ForEach-Object { $_.Name } | Where-Object { $_ }) -join ' / ')
    if (!$label) { $label = if ($hdmi.Name) { $hdmi.Name } else { 'NanoKVM' } }
    $entries += [pscustomobject]@{
        Id=$entries.Count+1; Name=$label; Bounds=$hdmi.Bounds; Rotation=$hdmi.Rotation; Identity=$hdmi.Path; Hdmi=$true
    }
    [pscustomobject]@{ Entries=$entries; Reason=$reason }
}

function Get-TidDisplayId([string]$Identity) {
    $sha=[Security.Cryptography.SHA256]::Create()
    try {return 'm'+[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Identity))).Replace('-','').Substring(0,20).ToLowerInvariant()}
    finally {$sha.Dispose()}
}
function Select-TidDisplays($Inventory,$Preference) {
    if (!$Preference) {return $Inventory}
    $list=@()
    foreach ($entry in $Inventory.Entries) {
        if ($entry.Hdmi -or ($entry.Identity -and (Get-TidDisplayId $entry.Identity) -in $Preference.monitors)) {
            $entry.Id=1+$list.Count
            $list+=$entry
        }
    }
    $Inventory.Entries=$list
    return $Inventory
}

# Only persist an already confirmed primary clone. Switching monitors stays transient.
function Save-TidStartupClone([string]$Root,[string]$OutputPath,[string]$ExpectedPrimary='') {
    $oldOutput=[NanoKvmDisplayLayout]::VerifiedOutput
    $created=$false
    $lock=[Threading.Mutex]::new($false,'Local\TID-Startup-Display',[ref]$created)
    try {
        if (!$created -or [TidConsole]::State() -ne 'unlocked') {throw 'Display busy or desktop unavailable'}
        $marker=Join-Path $Root 'startup-hdmi.txt'
        $marked=[IO.File]::Exists($marker)
        $live=[NanoKvmDisplayLayout]::Read()
        $clone=Get-KvmVerifiedClone ([NanoKvmDisplayLayout]::Screens($live)) $OutputPath
        if (!$clone -or ($OutputPath -and $clone.Output -ne $OutputPath)) {throw 'Unverified HDMI clone'}
        if ($marked -and [IO.File]::ReadAllText($marker).Trim() -ne $clone.Output) {throw 'Different startup HDMI'}
        [NanoKvmDisplayLayout]::VerifiedOutput=$clone.Output
        $screens=[NanoKvmDisplayLayout]::Screens($live)
        $primary=@($screens|Where-Object {$_.IsPrimary -and !$_.IsNanoKvm})
        if (![NanoKvmDisplayLayout]::MirrorsPrimary($screens) -or
            ($ExpectedPrimary -and $primary[0].Name.Trim() -ne $ExpectedPrimary)) {throw 'Not mirroring the requested primary'}
        $before=[NanoKvmDisplayLayout]::ReadSaved()
        [NanoKvmDisplayLayout]::RequireSameTargets($live,$before)
        $saved=[NanoKvmDisplayLayout]::Screens($before)
        if ([NanoKvmDisplayLayout]::MirrorsPrimary($saved)) {return 'already-mirrored'}
        [NanoKvmDisplayLayout]::RequireExtended($before)
        function LayoutKey($l,$all) {
            [NanoKvmDisplayLayout]::Geometry($l,[NanoKvmDisplayLayout]::Screens($l),$all)
        }
        if ((LayoutKey $before $false) -cne (LayoutKey $live $false)) {throw 'Saved physical geometry differs'}
        $newKey=LayoutKey $live $true
        $oldKey=LayoutKey $before $true
        $encoded=[NanoKvmDisplayLayout]::Encode($before)
        $name='startup-before-'+[guid]::NewGuid().ToString('N')+'.json'
        $backup=Join-Path $Root $name
        [IO.File]::WriteAllText($backup,(@{paths=$encoded[0];modes=$encoded[1];marked=$marked}|ConvertTo-Json -Compress))
        $b=[IO.File]::ReadAllText($backup)|ConvertFrom-Json
        $restore=[NanoKvmDisplayLayout]::Decode($b.paths,$b.modes)
        if ((LayoutKey $restore $true) -cne $oldKey) {throw 'Backup mismatch'}
        [NanoKvmDisplayLayout]::Set($live,$true)
        if ([TidConsole]::State() -ne 'unlocked' -or
            (LayoutKey ([NanoKvmDisplayLayout]::Read()) $true) -cne $newKey -or
            (LayoutKey ([NanoKvmDisplayLayout]::ReadSaved()) $true) -cne $oldKey) {throw 'Display changed'}
        $createdMarker=$false
        try {
            [NanoKvmDisplayLayout]::Save($live)
            foreach($layout in @([NanoKvmDisplayLayout]::ReadSaved(),[NanoKvmDisplayLayout]::Read())) {
                if (![NanoKvmDisplayLayout]::MirrorsPrimary([NanoKvmDisplayLayout]::Screens($layout)) -or
                    (LayoutKey $layout $true) -cne $newKey) {throw 'Startup clone not verified'}
            }
            if (!$marked) {
                $stream=[IO.File]::Open($marker,'CreateNew','Write','None')
                $createdMarker=$true
                try {$raw=[Text.Encoding]::UTF8.GetBytes($clone.Output);$stream.Write($raw,0,$raw.Length)} finally {$stream.Dispose()}
            }
            return "saved-primary-clone backup=$name"
        } catch {
            $problem=$_
            if ($createdMarker) {[IO.File]::Delete($marker)}
            [NanoKvmDisplayLayout]::RequireSameTargets($live,[NanoKvmDisplayLayout]::Read())
            if ((LayoutKey ([NanoKvmDisplayLayout]::ReadSaved()) $true) -cne $oldKey) {
                [NanoKvmDisplayLayout]::Save($restore)
            }
            if ((LayoutKey ([NanoKvmDisplayLayout]::Read()) $true) -cne $newKey) {[NanoKvmDisplayLayout]::Set($live,$false)}
            if ((LayoutKey ([NanoKvmDisplayLayout]::ReadSaved()) $true) -cne $oldKey -or
                (LayoutKey ([NanoKvmDisplayLayout]::Read()) $true) -cne $newKey) {throw "Rollback unverified. Backup $name"}
            throw $problem
        }
    } finally {
        [NanoKvmDisplayLayout]::VerifiedOutput=$oldOutput
        $lock.Dispose()
    }
}
