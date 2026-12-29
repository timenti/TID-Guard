param([Parameter(Mandatory=$true)][string]$Folder)
$ErrorActionPreference='Stop'
Add-Type -Path (Join-Path $PSHOME 'Microsoft.CodeAnalysis.dll')
Add-Type -Path (Join-Path $PSHOME 'Microsoft.CodeAnalysis.CSharp.dll')
$opts=[Microsoft.CodeAnalysis.CSharp.CSharpParseOptions]::Default
$hostOpts=$opts.WithPreprocessorSymbols([string[]]@('TID_HOST'))
foreach ($item in (Get-ChildItem -LiteralPath $Folder -File)) {
    if($item.Extension -notin @('.ps1','.cs')){throw 'Wrong source type'}
    if((Get-FileHash -LiteralPath $item.FullName).Hash -ne $item.BaseName){throw 'Source changed'}
    $s=[IO.File]::ReadAllText($item.FullName)
    if($item.Extension -eq '.cs'){
        foreach($opt in @($opts,$hostOpts)){
            $tree=[Microsoft.CodeAnalysis.CSharp.CSharpSyntaxTree]::ParseText($s,$opt)
            foreach($issue in $tree.GetDiagnostics()){
                if($issue.Severity.ToString() -eq 'Error'){throw ($item.Name+' '+$issue.Id)}
            }
        }
    }else{
        $t=$null
        $errors=$null
        [void][System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$errors)
        if($errors.Count){throw ($item.Name+' '+$errors[0].ErrorId)}
    }
}
