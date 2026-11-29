#Requires -Version 5.1
param([string]$SdkRoot=(Join-Path $PSScriptRoot '..\windows\connector'))
$ErrorActionPreference='Stop';Set-StrictMode -Version 2
. (Join-Path $SdkRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
. (Join-Path $PSScriptRoot 'Enable-AuthWireHistoryNativePath.ps1')
$original=(Get-Command Assert-AuthWireCandidatePath).ScriptBlock
$root=Join-Path ([IO.Path]::GetTempPath()) ('AuthWire-HistoryPath-'+[guid]::NewGuid().ToString('N'))
$checks=0
function Check([bool]$Value,[string]$Message){if(-not $Value){throw $Message};$script:checks++}
function Outcome($Action){try{return [pscustomobject]@{ok=$true;value=(& $Action)}}catch{return [pscustomobject]@{ok=$false;value=$_.Exception.GetBaseException().Message}}}
try{
 New-Item -ItemType Directory -Path $root|Out-Null
 $file=Join-Path $root 'record.json';[IO.File]::WriteAllText($file,'{"a":1}')
 $cases=@($root,$file,(Join-Path $root 'missing'),(Join-Path $root 'missing\child'),(Join-Path $root '.\record.json'),(Join-Path $root 'missing\..\record.json'),'relative.json','\\server\share\record.json',($file+':stream'),($file+':stream:other'))
 foreach($p in $cases){$before=Outcome {& $original $p};$after=Outcome {Assert-AuthWireHistoryNativePath $p};Check (($before.ok -eq $after.ok) -and ($before.value -ceq $after.value)) ('PATH_DIFFERENTIAL_'+$p)}
 $junction=Join-Path $root 'junction';$target=Join-Path $root 'target';New-Item -ItemType Directory -Path $target|Out-Null
 New-Item -ItemType Junction -Path $junction -Target $target|Out-Null
 foreach($p in @($junction,(Join-Path $junction 'missing'))){$result=Outcome {Assert-AuthWireHistoryNativePath $p};Check (-not $result.ok -and $result.value -ceq 'DEPLOYMENT_REPARSE_REJECTED') 'REPARSE_ANCESTOR_REJECTED'}
 $wrong=Outcome {Enable-AuthWireHistoryNativePath 'wrong'};Check (-not $wrong.ok -and $wrong.value -ceq 'HISTORY_NATIVE_PATH_ACK_REQUIRED') 'ACK_REQUIRED'
 $iterations=100;$beforeMs=(Measure-Command{for($i=0;$i -lt $iterations;$i++){$null=& $original $file}}).TotalMilliseconds
 Enable-AuthWireHistoryNativePath 'use_same_ancestor_checks_with_native_attributes'
 $afterMs=(Measure-Command{for($i=0;$i -lt $iterations;$i++){$null=Assert-AuthWireCandidatePath $file}}).TotalMilliseconds
 $bytes=Read-AuthWireCandidateBytes $file 65536;Check ([Text.Encoding]::UTF8.GetString($bytes) -ceq '{"a":1}') 'ORIGINAL_BYTE_READER_PRESERVED'
 $limit=Outcome {Read-AuthWireCandidateBytes $file 1};Check (-not $limit.ok -and $limit.value -ceq 'DEPLOYMENT_FILE_LIMIT') 'BYTE_LIMIT_RETAINED'
 $directory=Outcome {Read-AuthWireCandidateBytes $root 65536};Check (-not $directory.ok -and $directory.value -ceq 'DEPLOYMENT_FILE_LIMIT') 'DIRECTORY_RETAINED'
 $duplicate=Outcome {ConvertFrom-AuthWireCandidateJson ([Text.Encoding]::UTF8.GetBytes('{"a":1,"a":2}'))};Check (-not $duplicate.ok) 'STRICT_JSON_RETAINED'
 $fields=Outcome {Assert-AuthWireCandidateFields ([pscustomobject]@{a=1;b=2}) @('a')};Check (-not $fields.ok) 'FIELD_VALIDATION_RETAINED'
 $again=Outcome {Enable-AuthWireHistoryNativePath 'use_same_ancestor_checks_with_native_attributes'};Check (-not $again.ok -and $again.value -ceq 'HISTORY_NATIVE_PATH_SOURCE_CHANGED') 'CHANGED_SOURCE_REJECTED'
 [ordered]@{status='history_native_path_checks_passed';checks=$checks;iterations=$iterations;original_path_ms=$beforeMs;native_path_ms=$afterMs;customer_network=$false;authority_changed=$false;installed_source_changed=$false}|ConvertTo-Json -Compress
}finally{
 Set-Item -Path Function:script:Assert-AuthWireCandidatePath -Value $original
 if(Test-Path (Join-Path $root 'junction')){[IO.Directory]::Delete((Join-Path $root 'junction'))}
 if(Test-Path $root){Remove-Item -LiteralPath $root -Recurse -Force}
}
