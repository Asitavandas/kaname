#Requires -Version 5.1
param([string]$SdkRoot=(Join-Path $PSScriptRoot '..\windows\connector'))
$ErrorActionPreference='Stop';Set-StrictMode -Version 2
. (Join-Path $SdkRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
foreach($f in @('Invoke-AuthWireConnectorProbeJob.ps1','Invoke-AuthWireCandidateJob.ps1','DeploymentScope.ps1','CombinedCandidateContent.ps1','Invoke-AuthWireCombinedJob.ps1','CombinedDeploymentScope.ps1','Invoke-AuthWireCombinedScopeJob.ps1','SysvolInventory.ps1','StagingFilesystem.ps1','CombinedStagingPreview.ps1')){. (Join-Path $SdkRoot $f)}
. (Join-Path $PSScriptRoot '..\windows\connector\GpoActivationScope.ps1')
$script:checks=0
function Check([bool]$Value,[string]$Name){if(-not $Value){throw ('ACTIVATION_FIXTURE:'+ $Name)};$script:checks++}
function Reject($Fn,[string]$Name){$failed=$false;try{& $Fn|Out-Null}catch{$failed=$true};Check $failed $Name}
function Clone($V){return ($V|ConvertTo-Json -Depth 12 -Compress|ConvertFrom-Json)}
$b=@{instance_id=[guid]::NewGuid().ToString('D');connector_id=[guid]::NewGuid().ToString('D');generation=1;host_guid=[guid]::NewGuid().ToString('D');host_fqdn='dc01.lab.example';service_sid='S-1-5-21-1-2-3-1648';appliance_fqdn='controller.lab.example';appliance_tls_sha256=('a'*64);channel_key_sha256=('b'*64)}
$t=[pscustomobject]@{candidate_id=[guid]::NewGuid().ToString('D');network_candidate_id=[guid]::NewGuid().ToString('D');plan_id=[guid]::NewGuid().ToString('D');plan_version=1;gpo_id=[guid]::NewGuid().ToString('D');approval_sha256=('a'*64);manifest_sha256=('b'*64);network_manifest_sha256=('c'*64);draft_sha256=('d'*64);dependency_sha256=('e'*64);publisher_thumbprint=('A'*40);root_thumbprint=('b'*40);machine_profile_id=[guid]::NewGuid().ToString('D');machine_profile_version=3;domain='lab.example';group_sid='S-1-5-21-1-2-3-1647';content_result_sha256=('f'*64);target_sids_sha256=('0'*64);target_count=3}
$protected=[guid]::NewGuid().ToString('D');$domain='DC=lab,DC=example';$empty=Get-AuthWireCandidateHash ([byte[]]@())
$cs=@(
 [pscustomobject]@{sid='S-1-5-21-1-2-3-1105';guid=[guid]::NewGuid().ToString('D');name='FIRST';dn=('CN=FIRST,CN=Computers,'+$domain)},
 [pscustomobject]@{sid='S-1-5-21-1-2-3-1625';guid=[guid]::NewGuid().ToString('D');name='SECOND';dn=('CN=SECOND,OU=Client,'+$domain)},
 [pscustomobject]@{sid='S-1-5-21-1-2-3-1644';guid=[guid]::NewGuid().ToString('D');name='THIRD';dn=('CN=THIRD,CN=Computers,'+$domain)})
$ns=@(
 [pscustomobject]@{dn=$domain;guid=[guid]::NewGuid().ToString('D');kind='domainDNS';gp_options=0;gp_link_sha256=$empty},
 [pscustomobject]@{dn=('CN=Computers,'+$domain);guid=[guid]::NewGuid().ToString('D');kind='container';gp_options=0;gp_link_sha256=$empty},
 [pscustomobject]@{dn=('OU=Client,'+$domain);guid=[guid]::NewGuid().ToString('D');kind='organizationalUnit';gp_options=0;gp_link_sha256=$empty})
$t.target_sids_sha256=Get-AuthWireScopeSidHash @($cs|ForEach-Object sid)
$at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
function Review($C=$cs,$N=$ns,$T=$t,$D=$domain,$P=$protected){New-AuthWireGpoActivationScopeCore $T $b $P $D $C $N ('e'*64) $at}
$r=Review
Check ($r.proposed_link.dn -ceq $domain -and $r.proposed_link.kind -ceq 'domainDNS') 'mixed Computers and OU require common domain link'
Check (-not $r.can_apply_gpo -and -not $r.can_link -and $r.read_only -and -not $r.endpoint_configuration_changed) 'observation grants no activation'
Check ($r.expires_at-$r.observed_at -eq 90 -and -not $r.proposed_link.enforced) 'bounded observation and no enforced link'
Check ($r.blockers -contains 'GPO_LINK_PERMISSION_UNVERIFIED') 'GpoEdit is never inferred as OU link permission'
$bad=Clone $cs;$bad[0].dn='CN=FIRST,OU=Client,'+$domain;$bad[2].dn='CN=THIRD,OU=Client,'+$domain
$same=Review $bad @($ns[0],$ns[2])
Check ($same.proposed_link.dn -ceq ('OU=Client,'+$domain)) 'same OU selects nearest common linkable container'
$nested=Clone $bad;$nested[0].dn='CN=FIRST,OU=Nested,OU=Client,'+$domain
$extra=[pscustomobject]@{dn=('OU=Nested,OU=Client,'+$domain);guid=[guid]::NewGuid().ToString('D');kind='organizationalUnit';gp_options=0;gp_link_sha256=$empty}
Check ((Review $nested @($ns[0],$ns[2],$extra)).proposed_link.dn -ceq ('OU=Client,'+$domain)) 'nested OU computes common ancestor'
$blocked=Clone $ns;$blocked[2].gp_options=1;$v=Review $cs $blocked
Check ($v.inheritance_blocked_sids.Count -eq 1 -and $v.inheritance_blocked_sids[0] -ceq $cs[1].sid -and $v.blockers -contains 'INHERITANCE_BLOCK_REQUIRES_NARROWER_LINKS') 'inheritance blocking is not bypassed by enforcement'
Check ((Review $bad @($blocked[0],$blocked[2])).inheritance_blocked_sids.Count -eq 0) 'block on selected OU does not block its own link'
$escape=Clone $ns;$escape[2].dn='OU=Test\, Clients,'+$domain;$ec=Clone $bad;foreach($c in $ec){$c.dn='CN='+$c.name+','+$escape[2].dn}
Check ((Review $ec @($escape[0],$escape[2])).proposed_link.dn -ceq $escape[2].dn) 'escaped comma is not a DN separator'
$changed=Clone $ns;$changed[0].gp_link_sha256='a'*64
Check ((Get-AuthWireScopeDataHash (Review $cs $changed)) -cne (Get-AuthWireScopeDataHash $r)) 'existing link drift changes signed observation'
$bad=Clone $cs;$bad[0].sid=$bad[1].sid;Reject {Review $bad} 'duplicate SID'
$bad=Clone $cs;$bad[0].guid=$bad[1].guid;Reject {Review $bad} 'duplicate computer GUID'
$bad=Clone $cs;$bad[0].sid='S-1-5-21-9-2-3-1105';Reject {Review $bad} 'foreign domain SID'
$bad=Clone $cs;$bad[0].dn='CN=FIRST,CN=Computers,DC=other,DC=example';Reject {Review $bad} 'foreign DN'
$bad=Clone $cs;$bad[0].sid='S-1-5-21-1-2-3-9999';Reject {Review $bad} 'changed target membership'
Reject {Review $cs @($ns[0],$ns[1])} 'missing OU'
$bad=Clone $ns;$bad[2].guid=$bad[0].guid;Reject {Review $cs $bad} 'duplicate container GUID'
$bad=Clone $ns;$bad[2].kind='container';Reject {Review $cs $bad} 'container class mismatch'
$bad=Clone $ns;$bad[2].gp_options=2;Reject {Review $cs $bad} 'unknown inheritance flag'
$bad=Clone $ns;$bad[2].gp_options=$true;Reject {Review $cs $bad} 'boolean masquerading as integer'
Reject {Review $cs $ns $t 'DC=other,DC=example'} 'unrelated domain anchor'
Reject {Review $cs $ns $t $domain $t.gpo_id} 'protected trust GPO'
Reject {Get-AuthWireActivationParents 'CN=test\' $domain} 'unterminated DN escape'
Reject {Get-AuthWireActivationParents ('CN=A+CN=B,'+$domain) $domain} 'ambiguous multivalued RDN'

Initialize-AuthWireStagingFilesystemTypes
$root=Join-Path ([IO.Path]::GetTempPath().TrimEnd('\')) ('AuthWire-ActivationFixture-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -Path $root -ItemType Directory
try{
 $null=New-Item -Path (Join-Path $root 'Machine'),(Join-Path $root 'User') -ItemType Directory
 [IO.File]::WriteAllText((Join-Path $root 'GPT.INI'),"[General]`r`nVersion=0`r`n")
 [IO.File]::WriteAllText((Join-Path $root 'GPO.cmt'),'fixture metadata')
 $baseline=(Get-AuthWireSysvolInventory $root).Sha256
 $target=Clone $t
 $target.manifest_sha256=Get-AuthWireCandidateHash ([Text.Encoding]::UTF8.GetBytes('fixture signed manifest'))
 $folder=Join-Path (Join-Path $root 'Machine') ('AuthWire-'+([guid]$target.plan_id).ToString('N')+'-v'+$target.plan_version+'-'+$target.manifest_sha256)
 $null=New-Item -Path (Join-Path $folder 'enrollment'),(Join-Path $folder 'network') -ItemType Directory -Force
 foreach($name in Get-AuthWireCombinedStagingNames){
  $data=if($name -ceq 'signed-manifest.json'){'fixture signed manifest'}else{'fixture '+$name}
  [IO.File]::WriteAllText((Join-Path $folder $name.Replace('/','\')),$data)
 }
 $lease=[AuthWire.Staging.TreeLeaseV1]::Tree($folder,$false)
 try{$expected=Get-AuthWireStagingFilesystemDigest (Get-AuthWireStagingFilesystemRows $lease)}finally{$lease.Dispose()}
 $request=[pscustomobject]@{format='AuthWireStagedGpoActivationScopeRequestV1';target=$target;stage_job_id=[guid]::NewGuid().ToString('D');stage_result_sha256=('a'*64);staged_tree_sha256=$expected;baseline_inventory_sha256=$baseline}
 Assert-AuthWireStagedActivationScopeRequest $request
 $inventory=Get-AuthWireStagedActivationInventory $root $request
 Check ($inventory.tree_sha256 -ceq $expected -and $inventory.baseline_inventory_sha256 -ceq $baseline) 'native staged tree and outside baseline match'
 $bad=Clone $request;$bad.staged_tree_sha256='b'*64
 Reject {Get-AuthWireStagedActivationInventory $root $bad} 'accepted staged digest mismatch'
 $bad=Clone $request;$bad|Add-Member -NotePropertyName path -NotePropertyValue 'C:\unapproved'
 Reject {Assert-AuthWireStagedActivationScopeRequest $bad} 'request cannot specify a filesystem path'
 $file=Join-Path $folder 'README.txt';$original=[IO.File]::ReadAllBytes($file)
 [IO.File]::WriteAllText($file,'staged file drift')
 Reject {Get-AuthWireStagedActivationInventory $root $request} 'staged file drift'
 [IO.File]::WriteAllBytes($file,$original)
 [IO.File]::WriteAllText((Join-Path $root 'User\unexpected.txt'),'unowned setting')
 Reject {Get-AuthWireStagedActivationInventory $root $request} 'unexpected policy outside staged tree'
}finally{Remove-Item -LiteralPath $root -Recurse -Force}

$staged=Add-AuthWireStagedActivationBinding (Review $cs $ns $target) $request
Check ($staged.stage.stage_job_id -ceq $request.stage_job_id -and $staged.stage.stage_result_sha256 -ceq $request.stage_result_sha256 -and $staged.stage.staged_tree_sha256 -ceq $expected) 'signed scope identifies original stage result'
Check ($staged.blockers -contains 'ACTIVATION_SINGLE_COMPUTER_OU_REQUIRED') 'three-computer domain scope is blocked for single endpoint pilot'
Reject {Add-AuthWireStagedActivationBinding (Clone $r) $request} 'another staged target cannot reuse directory evidence'
$rsa=[Security.Cryptography.RSACng]::new(2048)
try{
 $proof=New-AuthWireGpoActivationScopeProof $r $rsa
 $raw=[Convert]::FromBase64String($proof.body_base64);$hash=Get-AuthWireCandidateHash $raw
 $frame=[Text.Encoding]::ASCII.GetBytes("AUTHWIRE-GPO-ACTIVATION-SCOPE-V1`n"+$hash+"`n")
 Check ($hash -ceq $proof.body_sha256 -and $rsa.VerifyData($frame,[Convert]::FromBase64String($proof.signature),[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)) 'real CNG binds exact body bytes and separate purpose'
 $other=[Text.Encoding]::ASCII.GetBytes("AUTHWIRE-UNANSWERED-POLL-REVIEW-V1`n"+$hash+"`n")
 Check (-not $rsa.VerifyData($other,[Convert]::FromBase64String($proof.signature),[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)) 'signature is not a cleanup or execution proof'
 $afterStage=New-AuthWireGpoActivationScopeProof $staged $rsa
 $stageFrame=[Text.Encoding]::ASCII.GetBytes("AUTHWIRE-STAGED-GPO-ACTIVATION-SCOPE-V1`n"+$afterStage.body_sha256+"`n")
 Check ($afterStage.format -ceq 'AuthWireStagedGpoActivationScopeProofV1' -and $rsa.VerifyData($stageFrame,[Convert]::FromBase64String($afterStage.signature),[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)) 'post-stage proof uses a distinct signature purpose'
}finally{$rsa.Dispose()}
[ordered]@{status='gpo_activation_scope_checks_passed';checks=$script:checks;real_cng=$true;directory_data_simulated=$true;gpo_link_changed=$false;endpoint_changed=$false}|ConvertTo-Json -Compress
