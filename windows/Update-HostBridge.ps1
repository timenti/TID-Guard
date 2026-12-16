# Run in the Windows user's existing PortableKVM installation context.
# Does not change profile, secrets or device grants.
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$base=Join-Path $env:LOCALAPPDATA PortableKVM
$bin=Join-Path $base bin
$exe=Join-Path $bin KvmHostBridge.exe
$runtime=Join-Path $base runtime
function Digest([string]$path){(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash}
function Plain([string]$path){if((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'unexpected link'}}
function Lifecycle($app){
 $result=@()
 foreach($dir in Get-ChildItem -LiteralPath $runtime -Directory -Filter 'host-*'){
  Plain $dir.FullName
  $file=Join-Path $dir.FullName 'bridge-lifecycle.json'
  if(!(Test-Path -LiteralPath $file)){continue}
  Plain $file
  $m=Get-Content -LiteralPath $file -Raw|ConvertFrom-Json
  if($m.pid -eq $app.Id -and $m.phase -eq 'running' -and $m.started_utc -ceq $app.StartTime.ToUniversalTime().ToString('o') -and $m.instance -cmatch '^[0-9a-f]{32}$'){
   $result+=@{dir=$dir.FullName;data=$m}
  }
 }
 if($result.Count -eq 1){return $result[0]}
}
function Graceful($app){
 $life=Lifecycle $app
 if(!$life){throw 'unexpected lifecycle'}
 $m=$life.data
 $target=Join-Path $life.dir 'bridge-stop.request'
 $tmp=$target+'.'+[guid]::NewGuid().ToString('N')
 $request=@{pid=$m.pid;started_utc=$m.started_utc;instance=$m.instance}|ConvertTo-Json -Compress
 [IO.File]::WriteAllText($tmp,$request,[Text.UTF8Encoding]::new($false))
 if(Test-Path -LiteralPath $target){Plain $target;[IO.File]::Replace($tmp,$target,($tmp+'.old'))}else{[IO.File]::Move($tmp,$target)}
 if(!$app.WaitForExit(15000)){throw 'draining still active'}
}
function WaitReady($hash){
 for($i=0;$i -lt 40;$i++){
  Start-Sleep -Milliseconds 500
  $live=@(Get-Process KvmHostBridge -ErrorAction SilentlyContinue)
  if($live.Count -eq 1 -and $live[0].Path -eq $exe -and (Lifecycle $live[0]) -and (Digest $exe) -eq $hash){
   $list=[Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
   if(28507 -in $list.Port){return $live[0]}
  }
 }
 throw 'controller did not start listener'
}
function Idle($app){
 if(!(Lifecycle $app)){throw 'bridge unavailable'}
 for($i=0;$i -lt 12;$i++){
  $tcp=@(Get-NetTCPConnection -OwningProcess $app.Id)
  if(28507 -in $tcp.LocalPort -and !@($tcp|Where-Object State -eq Established).Count){return}
  Start-Sleep -Milliseconds 400
 }
 throw 'bridge busy or offline'
}
foreach($f in $base,$bin,$exe,$runtime){Plain $f}
$oldHash=Digest $exe
$sourcePath=Join-Path $PSScriptRoot 'Storage\HostBridge.cs'
Plain $sourcePath
$srcHash=Digest $sourcePath
$apps=@(Get-Process KvmHostBridge)
if($apps.Count -ne 1 -or $apps[0].Path -ne $exe -or (Digest $exe) -ne $oldHash){throw 'installation changed'}
$old=$apps[0]
if(!(Lifecycle $old)){throw 'lifecycle mismatch'}
$watch=@(Get-CimInstance Win32_Process -Filter 'Name=''powershell.exe'''|Where-Object {$_.CommandLine -match 'Start-PortableKVM\.ps1'})
if($watch.Count -ne 1){throw 'controller missing'}
$work=Join-Path $bin ('bridge-backup-'+[guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $work|Out-Null
"work="+[IO.Path]::GetFileName($work)
$source=Join-Path $work 'HostBridge.cs'
$next=Join-Path $work 'KvmHostBridge.exe'
$backup=Join-Path $work 'previous.exe'
$previous=Join-Path $work 'retired.exe'
$failed=Join-Path $work 'failed.exe'
[IO.File]::Copy($exe,$backup,$false)
if((Digest $backup) -ne $oldHash){throw 'backup failed'}
'backup verified'
[IO.File]::Copy($sourcePath,$source,$false)
if((Digest $source) -ne $srcHash){throw 'source mismatch'}
'source verified'
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $compiler /nologo /codepage:65001 /target:exe /platform:x64 /optimize+ "/out:$next" /reference:System.Web.Extensions.dll /reference:System.Security.dll $source |Out-Null
if($LASTEXITCODE){throw 'compile failed'}
$hash=Digest $next
"candidate=$hash"
$testTemp=$env:TEMP
foreach($testDir in @($testTemp)){
 try{
  $env:TEMP=$testDir
  $self= & $next --self-test|ConvertFrom-Json
  if($LASTEXITCODE -ne 0 -or !$self.ok -or !$self.fixture_cleaned -or $self.tests.Count -lt 19){throw 'self test failed'}
  "Test "+$testDir.Substring(0,1)+" OK tests="+$self.tests.Count+" cleaned="+$self.fixture_cleaned
 }finally{$env:TEMP=$testTemp}
}
Idle $old
if((Digest $exe) -ne $oldHash -or (Digest $next) -ne $hash){throw 'changed'}
$swapped=$false
try {
 Graceful $old
 [IO.File]::Replace($next,$exe,$previous)
 $swapped=$true
 if((Digest $previous) -ne $oldHash){throw 'backup changed'}
 $new=WaitReady $hash
 Start-Sleep -Seconds 3
 if($new.HasExited -or !(Lifecycle $new)){throw 'unstable'}
 "ACTIVATED pidChanged="+($new.Id -ne $old.Id)+" ready="+(@(Get-NetTCPConnection -OwningProcess $new.Id -State Listen -LocalPort 28507).Count -eq 1)
 "backup verified="+((Digest $backup) -eq $oldHash)
} catch {
 $reason=$_.Exception.Message
 if($swapped -and (Digest $exe) -eq $hash -and (Digest $backup) -eq $oldHash){
  $live=@(Get-Process KvmHostBridge -ErrorAction SilentlyContinue)
  if($live.Count -eq 1 -and $live[0].Path -eq $exe){Graceful $live[0]}
  [IO.File]::Replace($previous,$exe,$failed)
 }
 $restored=WaitReady $oldHash
 "Previous bridge running="+(!$restored.HasExited)
 throw $reason
}
