# No profile, drive, network, or Windows session changes.
param([Parameter(Mandatory=$true)][string]$Executable)
$ErrorActionPreference='Stop'
$assembly=[Reflection.Assembly]::LoadFrom((Resolve-Path $Executable).Path)
$kind=$assembly.GetType('DriveWake',$true)
function New-DriveWakePlan { [Activator]::CreateInstance($kind) }
function Assert-WakeState([bool]$ok,[string]$description) {
    if (!$ok) { throw $description }
}
foreach ($firstSleep in $false,$true) {
    foreach ($firstUnlock in $false,$true) {
        $plan=New-DriveWakePlan
        $plan.Pause($firstSleep,$true,$true)
        $plan.Pause(!$firstSleep,$false,$true)
        Assert-WakeState (!$plan.Take($true,$false)) 'Reconnect while asleep or locked'
        $plan.Wake($firstUnlock)
        Assert-WakeState (!$plan.Take($true,$false)) 'Both Resume and Unlock must arrive'
        $plan.Wake($firstUnlock)
        Assert-WakeState (!$plan.Take($true,$false)) 'Duplicate wake event cleared the other pause'
        $plan.Wake(!$firstUnlock)
        Assert-WakeState (!$plan.Take($true,$true)) 'Overlapping connection attempts'
        Assert-WakeState ($plan.Take($true,$false)) 'Lost the previous mount'
        $plan.Wake($true)
        $plan.Wake($false)
        Assert-WakeState (!$plan.Take($true,$false)) 'Duplicate approval'
    }
}
foreach ($sleep in $false,$true) {
    $plan=New-DriveWakePlan
    $plan.Pause($sleep,$true,$true)
    $plan.Wake(!$sleep)
    Assert-WakeState ($plan.Take($true,$false)) 'No request after a single transition'
    foreach ($reason in 'disconnected','disabled','cancel','opt-out','interrupted') {
        $plan=New-DriveWakePlan
        $plan.Pause($sleep,($reason -ne 'disconnected'),($reason -ne 'disabled'))
        $plan.Wake(!$sleep)
        if ($reason -eq 'cancel') { $plan.Cancel() }
        if ($reason -eq 'interrupted') { $plan.Pause($sleep,$false,$true) }
        Assert-WakeState (!$plan.Take(($reason -ne 'opt-out'),$false)) "Unexpected request after $reason"
        if ($reason -ne 'interrupted') {
            Assert-WakeState (!$plan.Pending) "Stale request after $reason"
        }
    }
}
$plan=New-DriveWakePlan
foreach($delay in 5000,15000,30000,60000,60000){
    Assert-WakeState ($plan.RetryDelay() -eq $delay) 'Backoff'
    Assert-WakeState ($plan.Take($true,$false)) 'Retry not scheduled'
}
$plan.ResetDelay()
Assert-WakeState ($plan.RetryDelay() -eq 5000) 'Reset after successful mount'
$plan.Cancel()
Assert-WakeState (!$plan.Take($true,$false)) 'Manual disconnect did not cancel retry'
foreach ($fresh in $true,$false) {
    foreach ($remembered in $true,$false) {
        foreach ($pending in $true,$false) {
            $action=$kind::ActionFor($true,$fresh,$remembered,$pending)
            if($fresh -or !$remembered -or $pending){
                Assert-WakeState ($null -eq $action) 'Unexpected background request'
            }else{
                Assert-WakeState ($action -eq 'restore') 'Expected silent restore'
            }
        }
    }
}
Assert-WakeState ($kind::ActionFor($false,$true,$false,$true) -eq 'open') 'Pairing'
Assert-WakeState ($kind::ActionFor($false,$false,$false,$false) -eq 'open') 'Manual reconnect'
Assert-WakeState ($kind::ActionFor($false,$false,$true,$false) -eq 'restore') 'Trusted reconnect'
Write-Output 'Drive wake policy passed'
