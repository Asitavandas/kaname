#Requires -Version 5.1
# Explicit local maintenance only. No cache, permission changes or expiry changes.
# The permanent service and its signed installed source are not modified.
function Assert-AuthWireHistoryNativePath([string]$Path){
 if(-not [IO.Path]::IsPathRooted($Path) -or $Path.StartsWith('\\') -or $Path -match ':.*:'){throw 'DEPLOYMENT_PATH_REJECTED'}
 $full=[IO.Path]::GetFullPath($Path);$part=$full
 while($part){
  try{
   $attributes=[IO.File]::GetAttributes($part)
   if($attributes -band [IO.FileAttributes]::ReparsePoint){throw 'DEPLOYMENT_REPARSE_REJECTED'}
  }catch [IO.FileNotFoundException]{}catch [IO.DirectoryNotFoundException]{}
  $parent=[IO.Path]::GetDirectoryName($part);if($parent -eq $part){break};$part=$parent
 }
 return $full
}
function Enable-AuthWireHistoryNativePath([string]$Acknowledge){
 if($Acknowledge -cne 'use_same_ancestor_checks_with_native_attributes'){throw 'HISTORY_NATIVE_PATH_ACK_REQUIRED'}
 $current=(Get-Command Assert-AuthWireCandidatePath -CommandType Function -ErrorAction Stop).ScriptBlock.ToString().Replace("`r`n","`n")
 $sha=[Security.Cryptography.SHA256]::Create()
 try{$digest=([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($current)))).Replace('-','').ToLowerInvariant()}finally{$sha.Dispose()}
 if($digest -cne 'adb1c151e745583b0b3f9327bff5656462aa5eb2e21b27bec3a786b66b8f1994'){throw 'HISTORY_NATIVE_PATH_SOURCE_CHANGED'}
 Set-Item -Path Function:script:Assert-AuthWireCandidatePath -Value ${function:Assert-AuthWireHistoryNativePath}
}
