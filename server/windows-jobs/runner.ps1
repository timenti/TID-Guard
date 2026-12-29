# Read-only parent-launch evidence; never records the encoded command or URLs.
function Get-JobLaunchExceptionChain($Exception) {
    $items = @(); $depth = 0
    while ($null -ne $Exception -and $depth -lt 6) {
        $native = $null
        if ($Exception -is [ComponentModel.Win32Exception]) { $native = $Exception.NativeErrorCode }
        $items += @{ type=$Exception.GetType().FullName; hresult=$Exception.HResult; native_error_code=$native }
        $Exception = $Exception.InnerException; $depth++
    }
    return $items
}

function New-PrivateJobDirectory([string]$Path) {
    if ([IO.File]::Exists($Path) -or [IO.Directory]::Exists($Path)) { throw 'New job directory already exists.' }
    $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($currentSid)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
    foreach ($principal in @($currentSid, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new($principal,
            [Security.AccessControl.FileSystemRights]::FullControl, $inherit,
            [Security.AccessControl.PropagationFlags]::None, [Security.AccessControl.AccessControlType]::Allow)
        [void]$acl.AddAccessRule($rule)
    }
    [void][IO.Directory]::CreateDirectory($Path, $acl)
    $actual = [IO.Directory]::GetAccessControl($Path)
    if ($actual.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $currentSid.Value -or
        -not $actual.AreAccessRulesProtected) { throw 'New job directory privacy verification failed.' }
    foreach ($rule in $actual.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and
            $rule.IdentityReference.Value -notin @($currentSid.Value,'S-1-5-18')) {
            throw 'New job directory privacy verification failed.'
        }
    }
}

function Complete-JobDirectory {
    param([string]$JobDirectory,[string]$ReportPath,[string]$ArtifactPath,
          [bool]$ReportUploaded,[bool]$ReportWritten,[int]$JobExitCode,[string]$UploadErrorType,
          $UploadErrorHResult,$UploadNativeExitCode)
    # The report contents are never printed locally. This diagnostic contains
    # only a path, checksum and statuses; transport credentials are not inputs.
    $artifactCleaned = $false
    try {
        if ([IO.File]::Exists($ArtifactPath)) { [IO.File]::Delete($ArtifactPath) }
        $artifactCleaned = -not [IO.File]::Exists($ArtifactPath)
    } catch { $artifactCleaned = $false }
    if ($ReportUploaded) {
        if ([IO.File]::Exists($ReportPath)) { [IO.File]::Delete($ReportPath) }
        if ([IO.Directory]::Exists($JobDirectory)) { [IO.Directory]::Delete($JobDirectory) }
        return
    }
    if (-not [IO.File]::Exists($ReportPath)) {
        if ($artifactCleaned -and [IO.Directory]::Exists($JobDirectory)) { [IO.Directory]::Delete($JobDirectory) }
        return
    }
    $retainedState = 'result_upload_failed_report_retained'
    if (-not $ReportWritten) { $retainedState = 'report_write_unconfirmed_file_retained' }
    $diagnostic = [ordered]@{
        version = 1
        state = $retainedState
        job_exit_code = $JobExitCode
        report_path = $ReportPath
        report_sha256 = $null
        report_bytes = $null
        result_uploaded = $false
        report_write_complete = $ReportWritten
        upload_error_type = $UploadErrorType
        upload_error_hresult = $UploadErrorHResult
        upload_native_exit_code = $UploadNativeExitCode
        artifact_cleanup_complete = $artifactCleaned
        automatic_retry = $false
        diagnostic_saved = $false
    }
    try {
        $diagnostic.report_bytes = [IO.FileInfo]::new($ReportPath).Length
        $diagnostic.report_sha256 = (Get-FileHash -LiteralPath $ReportPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $localPath = Join-Path $JobDirectory 'delivery-failure.json'
        if ([IO.File]::Exists($localPath) -or [IO.Directory]::Exists($localPath)) { throw 'Diagnostic path already exists.' }
        $diagnostic.diagnostic_saved = $true
        $raw = [Text.UTF8Encoding]::new($false).GetBytes(($diagnostic | ConvertTo-Json -Compress))
        $stream = [IO.FileStream]::new($localPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try { $stream.Write($raw,0,$raw.Length); $stream.Flush($true) }
        finally { $stream.Dispose() }
    } catch {
        $diagnostic.diagnostic_saved = $false
        $diagnostic.diagnostic_error_type = $_.Exception.GetType().FullName
    }
    [Console]::Error.WriteLine(($diagnostic | ConvertTo-Json -Compress))
}

$ErrorActionPreference = 'Stop'
$jobDir = Join-Path ([IO.Path]::GetTempPath()) ('NanoKVM-' + [Guid]::NewGuid().ToString('N'))
New-PrivateJobDirectory $jobDir
$reportPath = Join-Path $jobDir 'result.json'
$jobArtifactPath = Join-Path $jobDir 'artifact.bin'
$pin = '@@TLS_PIN@@'
$stdout = ''
$stderr = ''
$code = 0
$artifactUploaded = $false
$resultUploaded = $false
$reportWritten = $false
$resultUploadErrorType = $null
$resultUploadErrorHResult = $null
$resultUploadNativeExitCode = $null
$launchDiagnostic = $null
function Convert-JobError([string] $text) {
    $text = $text -replace '(?m)^#< CLIXML\r?\n', ''
    [regex]::Replace($text, '(?s)<Objs\b[^>]*>.*?</Objs>', {
        param($match)
        try {
            $xml = [System.Xml.XmlDocument]::new()
            $xml.XmlResolver = $null
            $xml.LoadXml($match.Value)
            return ($xml.SelectNodes('/*/*[local-name()="S" and @S="Error"]') |
                ForEach-Object { [System.Xml.XmlConvert]::DecodeName($_.InnerText) }) -join ''
        } catch { return $match.Value }
    }).TrimEnd()
}
try {
    try {
        $body = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('@@SCRIPT_BASE64@@'))
        $body = '[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); $ProgressPreference = "SilentlyContinue"' + "`n" + $body
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($body))
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = Join-Path $PSHOME 'powershell.exe'
        $start.Arguments = '-NoLogo -NoProfile -NonInteractive -EncodedCommand ' + $encoded
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.StandardOutputEncoding = [Text.Encoding]::UTF8
        $start.StandardErrorEncoding = [Text.Encoding]::UTF8
        $start.EnvironmentVariables['NANOKVM_JOB_IMAGE'] = $jobArtifactPath
        $start.EnvironmentVariables['NANOKVM_JOB_ARTIFACT'] = $jobArtifactPath
        $launchDiagnostic = [ordered]@{
            stage = 'process_start_attempted'
            exception_chain = @()
        }
        $process = [Diagnostics.Process]::Start($start)
        $launchDiagnostic.stage = 'process_started'
        try {
            $outTask = $process.StandardOutput.ReadToEndAsync()
            $errTask = $process.StandardError.ReadToEndAsync()
            if (-not $process.WaitForExit(85000)) {
                $process.Kill()
                $code = 124
                throw 'Windows PowerShell job exceeded 85 seconds.'
            }
            $code = $process.ExitCode
            if ($outTask.Wait(1500)) { $stdout = $outTask.Result.TrimEnd() }
            if ($errTask.Wait(1500)) { $stderr = Convert-JobError $errTask.Result }
        } finally { $process.Dispose() }
        if ($code -eq 0 -and '@@ARTIFACT_URL@@' -and (Test-Path -LiteralPath $jobArtifactPath)) {
            if ([IO.FileInfo]::new($jobArtifactPath).Length -gt 64MB) { throw 'Job artifact exceeds 64 MiB.' }
            $null = & curl.exe --disable --noproxy '*' -fsSk --max-time 25 --pinnedpubkey $pin --upload-file $jobArtifactPath '@@ARTIFACT_URL@@'
            $artifactUploaded = $LASTEXITCODE -eq 0
            if (-not $artifactUploaded) { throw 'Job artifact upload failed.' }
        }
    } catch {
        if ($code -eq 0) { $code = 1 }
        $failure = $_
        if ($null -ne $launchDiagnostic -and $launchDiagnostic.stage -eq 'process_start_attempted') {
            $launchDiagnostic.stage = 'process_start_failed'
            $launchDiagnostic.exception_chain = @(Get-JobLaunchExceptionChain $failure.Exception)
        }
        $stderr += "`n" + $failure.Exception.Message
    }
    $limit = 7500
    $report = [ordered]@{
        exit_code = $code
        stdout = $stdout.Substring(0, [Math]::Min($limit, $stdout.Length))
        stderr = $stderr.Substring(0, [Math]::Min($limit, $stderr.Length))
        output_truncated = $stdout.Length -gt $limit -or $stderr.Length -gt $limit
        artifact_uploaded = $artifactUploaded
        screenshot_uploaded = $artifactUploaded -and '@@ARTIFACT_KIND@@' -eq 'jpg'
    }
    if ($null -ne $launchDiagnostic) { $report['launch_diagnostic'] = $launchDiagnostic }
    [IO.File]::WriteAllText($reportPath, ($report | ConvertTo-Json -Compress -Depth 6), [Text.UTF8Encoding]::new($false))
    $reportWritten = $true
    try {
        $null = & curl.exe --disable --noproxy '*' -fsSk --max-time 20 --pinnedpubkey $pin --upload-file $reportPath '@@RESULT_URL@@'
        $resultUploadNativeExitCode = $LASTEXITCODE
        if ($resultUploadNativeExitCode -ne 0) { throw 'Windows job result upload failed.' }
        $resultUploaded = $true
    } catch {
        $resultUploadErrorType = $_.Exception.GetType().FullName
        $resultUploadErrorHResult = $_.Exception.HResult
        # Preserve the job's original exit code and exact serialized report.
        # There is no automatic retry and no alternate transfer executable.
        throw 'Windows job result upload failed; exact local report retained.'
    }
} finally {
    Complete-JobDirectory -JobDirectory $jobDir -ReportPath $reportPath -ArtifactPath $jobArtifactPath `
        -ReportUploaded $resultUploaded -ReportWritten $reportWritten -JobExitCode $code -UploadErrorType $resultUploadErrorType `
        -UploadErrorHResult $resultUploadErrorHResult -UploadNativeExitCode $resultUploadNativeExitCode
}
