Add-Type -AssemblyName System.IO.Compression
$root = [IO.Path]::GetFullPath($archiveSource)
if (-not [IO.Directory]::Exists($root)) { throw 'Folder does not exist.' }
if (([IO.File]::GetAttributes($root) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Folder is a reparse point.' }
$root = $root.TrimEnd('\') + '\'
$pending = [Collections.Generic.Stack[string]]::new()
$pending.Push($root)
$items = 0
$inputBytes = 0L
$zip = [IO.Compression.ZipArchive]::new([IO.File]::Create($env:NANOKVM_JOB_ARTIFACT), [IO.Compression.ZipArchiveMode]::Create)
try {
    while ($pending.Count -gt 0) {
        foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($pending.Pop())) {
            $items++
            if ($items -gt 4096) { throw 'Archive exceeds 4,096 entries.' }
            $attributes = [IO.File]::GetAttributes($entry)
            if (($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Archive contains a reparse point.' }
            $relative = $entry.Substring($root.Length).Replace('\', '/')
            if (($attributes -band [IO.FileAttributes]::Directory) -ne 0) {
                $null = $zip.CreateEntry($relative + '/')
                $pending.Push($entry)
                continue
            }
            $inputBytes += [IO.FileInfo]::new($entry).Length
            if ($inputBytes -gt 256MB) { throw 'Source exceeds 256 MiB. Transfer it in parts instead.' }
            $file = [IO.File]::OpenRead($entry)
            try {
                $target = $zip.CreateEntry($relative).Open()
                try { $file.CopyTo($target) } finally { $target.Dispose() }
            } finally { $file.Dispose() }
        }
    }
} finally { $zip.Dispose() }
[pscustomobject]@{ entries = $items; input_bytes = $inputBytes } | ConvertTo-Json -Compress
