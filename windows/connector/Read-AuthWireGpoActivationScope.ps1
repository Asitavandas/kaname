#Requires -Version 5.1
param([Parameter(Mandatory=$true)][string]$SdkRoot,
 [Parameter(Mandatory=$true)][string]$TargetPath,
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-f0-9]{64}$')][string]$TargetSha256,
 [switch]$Staged)
$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';Set-StrictMode -Version 2
$key=$null;$rsa=$null
try{
 . (Join-Path $SdkRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
 foreach($f in @('Compare-AuthWireSigningKeyAcl.ps1','ConnectorChannelTypes.ps1','ConnectorChannelKey.ps1','New-AuthWireConnectorHealthProof.ps1','Invoke-AuthWireConnectorProbeJob.ps1','Invoke-AuthWireCandidateJob.ps1','DeploymentScope.ps1','CombinedCandidateContent.ps1','Invoke-AuthWireCombinedJob.ps1','CombinedDeploymentScope.ps1','Invoke-AuthWireCombinedScopeJob.ps1')){. (Join-Path $SdkRoot $f)}
 $config=ConvertFrom-AuthWireCandidateJson (Read-AuthWireCandidateBytes (Join-Path $SdkRoot 'service.json') 16384)
 if($config.RootPath -cne $SdkRoot){throw 'ACTIVATION_SDK_LOCATION_REJECTED'}
 $module=Join-Path $PSScriptRoot 'GpoActivationScope.ps1'
 $signature=Get-AuthenticodeSignature -LiteralPath $module
 if($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -cne $config.PublisherThumbprint){throw 'ACTIVATION_MODULE_SIGNATURE_REJECTED'}
 . $module
 $binding=@{};foreach($p in $config.Binding.PSObject.Properties){$binding[$p.Name]=$p.Value}
 $targetRaw=Read-AuthWireCandidateBytes $TargetPath 8192
 if((Get-AuthWireCandidateHash $targetRaw) -cne $TargetSha256){throw 'ACTIVATION_TARGET_BYTES_CHANGED'}
 $request=ConvertFrom-AuthWireCandidateJson $targetRaw
 $target=$request
 if($Staged){
  Assert-AuthWireStagedActivationScopeRequest $request
  $target=$request.target
  foreach($f in @('SysvolInventory.ps1','StagingFilesystem.ps1')){
   $path=Join-Path $SdkRoot $f
   $s=Get-AuthenticodeSignature -LiteralPath $path
   if($s.Status -ne 'Valid' -or $s.SignerCertificate.Thumbprint -cne $config.PublisherThumbprint){throw 'ACTIVATION_MODULE_SIGNATURE_REJECTED'}
   . $path
  }
  Initialize-AuthWireStagingFilesystemTypes
 }
 Import-Module ActiveDirectory -ErrorAction Stop
 Import-Module GroupPolicy -ErrorAction Stop
 $key=[Security.Cryptography.CngKey]::Open($config.KeyName,[Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider,[Security.Cryptography.CngKeyOpenOptions]::MachineKey)
 $rsa=[Security.Cryptography.RSACng]::new($key)
 $keyPath=Join-Path (Join-Path $env:ProgramData 'Microsoft\Crypto\Keys') $key.UniqueName
 Assert-AuthWireChannelPath $keyPath
 if(-not (Compare-AuthWireSigningKeyAcl $config.ExpectedKeySddl (Get-Acl -LiteralPath $keyPath).Sddl).AclEquivalent){throw 'ACTIVATION_KEY_ACL_MISMATCH'}
 # Validates the current service SID, host and non-exportable machine-key binding.
 $null=New-AuthWireConnectorPollProof -Binding $binding -ChannelKey $rsa
 $stage=if($Staged){$request}
 $body=Get-AuthWireGpoActivationScope $target $binding $config.PublisherThumbprint $config.BaseUrl $stage
 if([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $body.expires_at){throw 'ACTIVATION_OBSERVATION_EXPIRED'}
 New-AuthWireGpoActivationScopeProof $body $rsa | ConvertTo-Json -Depth 3 -Compress
}finally{if($rsa){$rsa.Dispose()};if($key){$key.Dispose()}}
