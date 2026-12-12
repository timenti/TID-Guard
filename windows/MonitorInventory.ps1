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

function Get-NanoKvmInventory($Layout, $Displays, $WindowsScreens, [string]$OutputDevicePath) {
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
        # Use the same live QueryDisplayConfig snapshot for identity and geometry.
        # WinForms can keep a stale screen list in a long-lived background agent.
        if ($source.sourceWidth -gt 0 -and $source.sourceHeight -gt 0) {
            $bounds = [System.Drawing.Rectangle]::new(
                [int]$source.sourceX, [int]$source.sourceY,
                [int]$source.sourceWidth, [int]$source.sourceHeight)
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
            Hdmi = [object]::ReferenceEquals($display, $paths[0])
        }
    }
    $hdmi = $targets | Where-Object Hdmi | Select-Object -First 1
    if (!$hdmi) { return [pscustomobject]@{ Entries=@(); Reason='hdmi_unidentified' } }
    $shared = @($targets | Where-Object { !$_.Hdmi -and $_.Source -eq $hdmi.Source })
    $reason = if ($shared.Count -gt 0) { 'hdmi_duplicated' } else { 'ready' }
    $entries = @()
    if ($reason -eq 'ready') {
        $desktops = @($targets | Where-Object { !$_.Hdmi } | Group-Object Source |
            ForEach-Object {
                $first = $_.Group[0]
                $names = @($_.Group.Name | Where-Object { $_ -and $_.Trim() } | Sort-Object -Unique)
                $ids = @($_.Group.Path | Sort-Object)
                [pscustomobject]@{ Name=$names -join ' / '; Bounds=$first.Bounds; Identity=$ids -join '|' }
            } | Sort-Object { $_.Bounds.Left }, { $_.Bounds.Top }, Identity)
        foreach ($desktop in $desktops) {
            $number = $entries.Count + 1
            $name = if ($desktop.Name) { $desktop.Name } else { ('Desktop {0}' -f $number) }
            $entries += [pscustomobject]@{ Id=$number; Name=$name; Bounds=$desktop.Bounds; Identity=$desktop.Identity; Hdmi=$false }
        }
    }
    $label = (@($shared.Name | Where-Object { $_ }) -join ' / ')
    if (!$label) { $label = if ($hdmi.Name) { $hdmi.Name } else { 'NanoKVM' } }
    $entries += [pscustomobject]@{
        Id=$entries.Count+1; Name=$label; Bounds=$hdmi.Bounds; Identity=$hdmi.Path; Hdmi=$true
    }
    [pscustomobject]@{ Entries=$entries; Reason=$reason }
}
