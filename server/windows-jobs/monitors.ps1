Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$jobImagePath = $env:NANOKVM_JOB_IMAGE

$screens = [Windows.Forms.Screen]::AllScreens
if ($monitorIndex -lt 0) {
    @(for ($i = 0; $i -lt $screens.Count; $i++) {
        $screen = $screens[$i]
        [pscustomobject]@{
            index = $i
            name = $screen.DeviceName
            primary = $screen.Primary
            x = $screen.Bounds.X
            y = $screen.Bounds.Y
            width = $screen.Bounds.Width
            height = $screen.Bounds.Height
        }
    }) | ConvertTo-Json -Compress
    return
}

if ($monitorIndex -ge $screens.Count) { throw 'Monitor does not exist in the active Windows session.' }
$bounds = $screens[$monitorIndex].Bounds
$bitmap = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
try {
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
        $bitmap.Save($jobImagePath, [Drawing.Imaging.ImageFormat]::Jpeg)
    } finally { $graphics.Dispose() }
} finally { $bitmap.Dispose() }
[pscustomobject]@{ index = $monitorIndex; width = $bounds.Width; height = $bounds.Height } |
    ConvertTo-Json -Compress
