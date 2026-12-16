# Exercise the packaged WinForms controls on a clean Windows runner.
param([Parameter(Mandatory=$true)][string]$Executable)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$assembly=[Reflection.Assembly]::LoadFrom((Resolve-Path $Executable).Path)
$type=$assembly.GetType('TIDDrive',$true)
$flags=[Reflection.BindingFlags]'Instance,NonPublic'
if (Test-Path -LiteralPath ($type.GetField('FileName',[Reflection.BindingFlags]'Static,NonPublic').GetValue($null))) {
    throw 'Drive UI tests require a clean Windows user.'
}
# Loading the same bytes twice creates incompatible type identities on .NET Framework.
$model=$assembly.GetType('OfflineModel',$true)
$model.GetMethod('Init').Invoke($null,$null)
$refs=$assembly.GetReferencedAssemblies()
$core=[Reflection.Assembly]::Load(($refs | Where-Object Name -eq 'Microsoft.Web.WebView2.Core').FullName)
$forms=[Reflection.Assembly]::Load(($refs | Where-Object Name -eq 'Microsoft.Web.WebView2.WinForms').FullName)
$view=$forms.GetType('Microsoft.Web.WebView2.WinForms.WebView2',$true)
$envType=$core.GetType('Microsoft.Web.WebView2.Core.CoreWebView2Environment',$true)
if (!$view.GetMethod('EnsureCoreWebView2Async',[Type[]]@($envType))) {
    throw 'Incompatible WebView2 component identities'
}
foreach ($fresh in $true,$false) {
    $form=[Activator]::CreateInstance($type,$flags,$null,[object[]]@($false),$null)
    try {
        $form.ShowInTaskbar=$false
        $form.Opacity=0
        $form.Show()
        if ($form.ClientSize.Width -lt 462) {throw 'DPI shrink on first show'}
        foreach ($dpi in 96,120,144,192,96) {
            $type.GetMethod('ResizeForDpi',$flags).Invoke($form,[object[]]@($dpi))
            $type.GetMethod('DashboardLayout',$flags).Invoke($form,[object[]]@($true))
            $keys=$type.GetField('shortcuts',$flags).GetValue($form)
            foreach ($key in $keys) {
                if (!$form.ClientRectangle.Contains($key.Bounds)) {throw 'Shortcut outside window'}
                if ($key.Height -lt 46*$dpi/96) {throw 'DPI shrink after monitor change'}
            }
            $type.GetMethod('DashboardLayout',$flags).Invoke($form,[object[]]@($false))
            $connect=$type.GetField('connect',$flags).GetValue($form)
            if (!$form.ClientRectangle.Contains($connect.Bounds)) {throw 'Cancel button outside window'}

            $type.GetMethod('ShowExpiry',$flags).Invoke($form,[object[]]@($fresh))
            $form.PerformLayout()
            [Windows.Forms.Application]::DoEvents()
            $actions=@($form.Controls | Where-Object {$_.Visible -and $_.GetType().Name -eq 'ActionKey'})
            if ($actions.Count -ne 1) {throw 'Expected only one retry action'}
            $button=$actions[0]
            if (-not $button.Enabled -or -not $form.ClientRectangle.Contains($button.Bounds)) {throw 'Unusable retry button'}
            foreach ($item in $form.Controls) {
                if ($item.Visible -and $item -ne $button -and $button.Bounds.IntersectsWith($item.Bounds)) {
                    throw ('Control overlaps retry button: '+$item.GetType().Name)
                }
            }
            $type.GetMethod('ResetUI',$flags).Invoke($form,$null)
            if (-not $type.GetField('paste',$flags).GetValue($form).Visible) {throw 'Missing paste on reset'}
        }
    } finally { $form.Dispose() }
}
Write-Output 'Drive retry layout passed'
