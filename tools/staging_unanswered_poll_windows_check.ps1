#Requires -Version 5.1
# Native CNG/NTFS fixture. Expired records and later no-job replies are explicit
# test data; no customer AD, GPO, network request or persistent worker is used.
param([string]$SdkRoot=(Join-Path $PSScriptRoot '..\windows\connector'))
$ErrorActionPreference='Stop';Set-StrictMode -Version 2
$key=$null;$rsa=$null;$root=$null;$checks=0;$nextProvider=$null
function Check([bool]$v,[string]$name){if(-not $v){throw ('POLL_RETIRE_FIXTURE:'+ $name)};$script:checks++}
function Reject($fn,[string]$name){$rejected=$false;try{& $fn|Out-Null}catch{$rejected=$true};Check $rejected $name}
function Clone($v){return ($v|ConvertTo-Json -Depth 20 -Compress|ConvertFrom-Json)}
function SaveFixture([string]$path,$v){[IO.File]::WriteAllText($path,($v|ConvertTo-Json -Depth 20 -Compress),[Text.UTF8Encoding]::new($false))}
try{
 . (Join-Path $SdkRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
 foreach($f in @('Compare-AuthWireSigningKeyAcl.ps1','ConnectorChannelTypes.ps1','ConnectorChannelKey.ps1','New-AuthWireConnectorHealthProof.ps1','Invoke-AuthWireConnectorProbeJob.ps1','Invoke-AuthWireCandidateJob.ps1','DeploymentScope.ps1','Invoke-AuthWireScopeJob.ps1','CombinedCandidateContent.ps1','Invoke-AuthWireCombinedJob.ps1','CombinedDeploymentScope.ps1','Invoke-AuthWireCombinedScopeJob.ps1','SysvolInventory.ps1','CombinedStagingPreview.ps1','StagingFilesystem.ps1','StagingWritePreclaim.ps1','StagingWriteTransport.ps1','StagingWriteConsumption.ps1','StagingWriteProcess.ps1','StagingWriteExecution.ps1','StagingWriteResult.ps1','StagingWriteCycle.ps1','StagingRollbackEvidence.ps1','StagingRollbackAuthorization.ps1','StagingRollbackExecution.ps1','StagingRollbackResult.ps1','StagingWritePollRecord.ps1','StagingWriteLifecycle.ps1')){. (Join-Path $SdkRoot $f)}
 Initialize-AuthWireStagingFilesystemTypes;Initialize-AuthWireWriteTransportTypes
 $parameters=[Security.Cryptography.CngKeyCreationParameters]::new()
 $parameters.Provider=[Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider
 $parameters.KeyCreationOptions=[Security.Cryptography.CngKeyCreationOptions]::MachineKey
 $parameters.ExportPolicy=[Security.Cryptography.CngExportPolicies]::None
 $parameters.KeyUsage=[Security.Cryptography.CngKeyUsages]::Signing
 $parameters.Parameters.Add([Security.Cryptography.CngProperty]::new('Length',[BitConverter]::GetBytes([int]3072),[Security.Cryptography.CngPropertyOptions]::None))
 $key=[Security.Cryptography.CngKey]::Create([Security.Cryptography.CngAlgorithm]::Rsa,('AuthWire-PollRetireFixture-'+[guid]::NewGuid().ToString('N')),$parameters)
 $rsa=[Security.Cryptography.RSACng]::new($key)
 $identity=[Security.Principal.WindowsIdentity]::GetCurrent();try{$sid=$identity.User.Value}finally{$identity.Dispose()}
 $b=@{instance_id=[guid]::NewGuid().ToString('D');connector_id=[guid]::NewGuid().ToString('D');generation=1;host_guid=[guid]::NewGuid().ToString('D');host_fqdn=([Environment]::MachineName.ToLowerInvariant()+'.lab.example');service_sid=$sid;appliance_fqdn='controller.lab.example';appliance_tls_sha256=('a'*64);channel_key_sha256=(Get-AuthWireChannelPublicKeyId $rsa)}
 $release=[guid]::NewGuid().ToString('D');$root=Get-AuthWireStagingWriteJournalRoot $b
 Check (-not(Test-Path $root)) 'unique fixture journal'
 New-Item -ItemType Directory $root|Out-Null
 $acl=[Security.AccessControl.DirectorySecurity]::new();$acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)');Set-Acl $root $acl
 Initialize-AuthWireWriteLifecycle $root $b $rsa;$life=Get-AuthWireWriteLifecyclePath $root $b
 $dir=Join-Path $life '000001';[AuthWire.Staging.TreeLeaseV1]::CreateNewDirectory($dir)
 $proof=New-AuthWireStagingWriteProof $b $rsa POLL @{capability='combined.filesystem.write.v1';release_id=$release}
 $f=[Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($proof.frame)).Split([char]10)
 $request=$f[10];$at=[long]$f[12]
 $start=[pscustomobject]@{format='AuthWireLifecyclePollStartedV1';binding_scope=(Get-AuthWireJobScope $b);release_id=$release;slot='000001';started_at=$at}
 $sent=[pscustomobject]@{format='AuthWireLifecyclePollSentV1';request_id=$request;proof_sha256=(Get-AuthWireWriteHash $proof);sent_at=$at}
 SaveFixture (Join-Path $dir 'poll-started.json') $start
 SaveFixture (Join-Path $dir 'poll-proof.json') ([pscustomobject]@{format='AuthWireLifecyclePollProofV1';proof=$proof})
 SaveFixture (Join-Path $dir 'poll-sent.json') $sent
 Reject {Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa} 'unexpired poll cannot retire'
 # Clock-shift only this test-owned signed POLL to avoid a six-minute sleep.
 $f[12]=([long]$f[12]-600).ToString();$f[13]=([long]$f[13]-600).ToString();$raw=[Text.Encoding]::ASCII.GetBytes(($f -join [char]10))
 $proof.frame=[Convert]::ToBase64String($raw);$proof.signature=[Convert]::ToBase64String($rsa.SignData($raw,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1))
 $start.started_at=[long]$f[12];$sent.sent_at=[long]$f[12];$sent.proof_sha256=Get-AuthWireWriteHash $proof
 SaveFixture (Join-Path $dir 'poll-started.json') $start
 SaveFixture (Join-Path $dir 'poll-proof.json') ([pscustomobject]@{format='AuthWireLifecyclePollProofV1';proof=$proof})
 SaveFixture (Join-Path $dir 'poll-sent.json') $sent
 $before=@{};foreach($p in Get-ChildItem $dir -File){$before[$p.Name]=[IO.File]::ReadAllBytes($p.FullName)}
 $claim=Clone $proof;$fields=[Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($claim.frame)).Split([char]10)
 $fields[0]='AUTHWIRE-STAGING-WRITE-JOB-CLAIM-V1';$fields[16]='/api/connector/v1/staging-write/claim';$raw=[Text.Encoding]::ASCII.GetBytes(($fields -join [char]10))
 $claim.frame=[Convert]::ToBase64String($raw);$claim.signature=[Convert]::ToBase64String($rsa.SignData($raw,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1))
 $claimSent=Clone $sent;$claimSent.proof_sha256=Get-AuthWireWriteHash $claim
 try{
  SaveFixture (Join-Path $dir 'poll-proof.json') ([pscustomobject]@{format='AuthWireLifecyclePollProofV1';proof=$claim});SaveFixture (Join-Path $dir 'poll-sent.json') $claimSent
  Reject {Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa} 'a correctly signed CLAIM cannot be retired as a POLL'
 }finally{foreach($n in $before.Keys){[IO.File]::WriteAllBytes((Join-Path $dir $n),$before[$n])}}
 $later=Join-Path $life '000002';[AuthWire.Staging.TreeLeaseV1]::CreateNewDirectory($later)
 try{
  foreach($n in $before.Keys){[IO.File]::WriteAllBytes((Join-Path $later $n),$before[$n])}
  $laterStart=Clone $start;$laterStart.slot='000002';SaveFixture (Join-Path $later 'poll-started.json') $laterStart
  Reject {Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa} 'older unanswered slot is not eligible'
 }finally{Remove-Item -LiteralPath $later -Recurse -Force}
 $review=Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa
 Check ($review.Proof.Body.request_id -ceq $request -and -not $review.Proof.Body.can_claim -and -not $review.Proof.Body.can_apply_gpo) 'review carries no write authority'
 $ack='retire_expired_unanswered_poll_preserve_unknown_outcome'
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $review 'wrong'} 'explicit acknowledgement required'
 $bad=Clone $review;$bad.Proof.Body.can_claim=$true;$bad.Proof=New-AuthWireUnansweredPollProof $bad.Proof.Body $rsa 'AUTHWIRE-UNANSWERED-POLL-REVIEW-V1';$bad.ProofSha256=Get-AuthWireWriteHash $bad.Proof
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $bad $ack} 'even signed claim authority is rejected'
 $bad=Clone $review;$bad.Proof.Body.request_id='0'*64;$bad.Proof=New-AuthWireUnansweredPollProof $bad.Proof.Body $rsa 'AUTHWIRE-UNANSWERED-POLL-REVIEW-V1';$bad.ProofSha256=Get-AuthWireWriteHash $bad.Proof
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $bad $ack} 'different nonce is rejected'
 $bad=Clone $review;$bad.Proof.Signature=[Convert]::ToBase64String([byte[]]::new(384));$bad.ProofSha256=Get-AuthWireWriteHash $bad.Proof
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $bad $ack} 'invalid review signature is rejected'
 $bad=Clone $review;$bad.Proof.Body.observed_at-=61;$bad.Proof.Body.expires_at-=61;$bad.Proof=New-AuthWireUnansweredPollProof $bad.Proof.Body $rsa 'AUTHWIRE-UNANSWERED-POLL-REVIEW-V1';$bad.ProofSha256=Get-AuthWireWriteHash $bad.Proof
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $bad $ack} 'expired review cannot close poll'
 $path=Join-Path $dir 'poll-started.json';[IO.File]::WriteAllBytes($path,($before['poll-started.json']+[Text.Encoding]::ASCII.GetBytes(' ')))
 try{Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $review $ack} 'changed original bytes require a new review'}finally{[IO.File]::WriteAllBytes($path,$before['poll-started.json'])}
 [IO.File]::WriteAllText((Join-Path $dir 'poll-response.json'),'{}')
 try{Reject {Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa} 'saved reply is not an unanswered poll'}finally{[IO.File]::Delete((Join-Path $dir 'poll-response.json'))}
 $wrong=@{};foreach($n in $b.Keys){$wrong[$n]=$b[$n]};$wrong.generation++
 Reject {Get-AuthWireUnansweredPollRetirementReview $root '000001' $wrong $rsa} 'binding generation cannot adopt poll'
 Check (-not(Test-Path (Join-Path $dir 'unanswered-poll-retired.json'))) 'negative cases write no retirement'
 $review=Get-AuthWireUnansweredPollRetirementReview $root '000001' $b $rsa
 $receipt=Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $review $ack
 Check ($receipt.Phase -ceq 'unanswered_poll_retired' -and $receipt.UnknownOutcomePreserved -and -not $receipt.ReplyReconstructed -and -not $receipt.NetworkSent -and -not $receipt.CanApplyGpo) 'explicit retirement preserves unknown outcome'
 foreach($n in $before.Keys){Check ((Get-AuthWireJobHash ([IO.File]::ReadAllBytes((Join-Path $dir $n)))) -ceq (Get-AuthWireJobHash $before[$n])) 'original bytes retained'}
 Check (-not(Test-Path (Join-Path $dir 'poll-response.json')) -and -not(Test-Path (Join-Path $dir 'completion.json'))) 'no response or no-job completion is reconstructed'
 Check ((Read-AuthWireLifecycleHistory $root $b $rsa).ActiveStates[0].Phase -ceq 'unanswered_poll_retired') 'reader verifies retirement without an offer'
 Reject {Complete-AuthWireUnansweredPollRetirement $root '000001' $b $rsa $review $ack} 'retirement cannot be replayed'
 $closedFile=Join-Path $dir 'unanswered-poll-retired.json';$saved=[IO.File]::ReadAllBytes($closedFile)
 try{
  $bad=Read-AuthWireStagingJournal $closedFile;$bad.Body.review.Body.can_apply_gpo=$true;SaveFixture $closedFile $bad
  Reject {Read-AuthWireLifecycleHistory $root $b $rsa} 'changed retirement proof stops history reader'
 }finally{[IO.File]::WriteAllBytes($closedFile,$saved)}
 # Only the network response provider below is simulated. Real lifecycle dispatch,
 # original retirement validation and later canonical no-job completion are used.
 $nextProvider=(Get-Command New-AuthWireLifecyclePoll).ScriptBlock
 $script:fixturePolls=0;$script:fixtureRequests=@()
 function New-AuthWireLifecyclePoll([string]$Life,[string]$Slot,[hashtable]$Binding,[string]$Release,[Security.Cryptography.RSACng]$Key,[string]$BaseUrl){
  $script:fixturePolls++
  $d=Join-Path $Life $Slot;[AuthWire.Staging.TreeLeaseV1]::CreateNewDirectory($d)
  $p=New-AuthWireStagingWriteProof $Binding $Key POLL @{capability='combined.filesystem.write.v1';release_id=$Release}
  $fields=[Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($p.frame)).Split([char]10);$id=$fields[10];$at=[long]$fields[12]
  $script:fixtureRequests+=,$id
  Write-AuthWireStagingJournal (Join-Path $d 'poll-started.json') ([pscustomobject]@{format='AuthWireLifecyclePollStartedV1';binding_scope=(Get-AuthWireJobScope $Binding);release_id=$Release;slot=$Slot;started_at=$at})
  Write-AuthWireStagingJournal (Join-Path $d 'poll-proof.json') ([pscustomobject]@{format='AuthWireLifecyclePollProofV1';proof=$p})
  $sent=[pscustomobject]@{format='AuthWireLifecyclePollSentV1';request_id=$id;proof_sha256=(Get-AuthWireWriteHash $p);sent_at=$at}
  Write-AuthWireStagingJournal (Join-Path $d 'poll-sent.json') $sent
  $reply=[pscustomobject]@{format=1;request_id=$id;scope_sha256=(Get-AuthWireJobScope $Binding);job_id='';operation='';lease_id='';intent_sha256='';expires_at=0;target=$null;write_authorized=$false;can_apply_gpo=$false}
  Write-AuthWireStagingJournal (Join-Path $d 'poll-response.json') ([pscustomobject]@{format='AuthWireLifecyclePollResponseV1';poll_sha256=(Get-AuthWireWriteHash $sent);received_at=$at;reply=$reply})
  return (Read-AuthWireLifecyclePoll $Life $Slot $Binding $Key)
 }
 $step=Invoke-AuthWireStagingWriteLifecycleStep $root $b $release $rsa 'https://fixture.invalid/'
 Check ($step.Phase -ceq 'no_job' -and $script:fixturePolls -eq 1 -and $script:fixtureRequests[0] -cne $request) 'next cycle uses a new nonce instead of replay'
 # Native archival of a retirement without fabricating a response for slot 1.
 foreach($i in 3..64){$s=New-AuthWireLifecyclePoll $life $i.ToString('D6') $b $release $rsa 'https://fixture.invalid/';$null=Complete-AuthWireLifecycleCycle $root $life $s $b $rsa}
 $archiveReview=Get-AuthWireWriteHistoryReview $root $b $rsa
 Check $archiveReview.Review.can_archive 'retired unanswered poll is archival eligible'
 $archive=Invoke-AuthWireWriteHistoryArchive $root $b $rsa $archiveReview 'archive_observed_history_preserve_all_evidence'
 Check ($archive.Phase -ceq 'history_archived') 'native archive accepts explicit retirement'
 $history=Read-AuthWireLifecycleHistory $root $b $rsa
 Check ($history.States[0].Phase -ceq 'unanswered_poll_retired' -and $history.ArchivedThrough -eq 64) 'archived unknown outcome still verifies'
 $step=Invoke-AuthWireStagingWriteLifecycleStep $root $b $release $rsa 'https://fixture.invalid/'
 Check ($step.Phase -ceq 'no_job' -and (Get-AuthWireLifecycleSlots $life 64)[0] -ceq '000065') 'post-archive cursor stays monotonic'
 [ordered]@{status='unanswered_poll_native_checks_passed';checks=$checks;real_cng=$true;real_ntfs_archive=$true;controller_replies_simulated=$true;expired_timestamps_shifted_in_fixture_only=$true;customer_network=$false;old_poll_replayed=$false;gpo_applied=$false}|ConvertTo-Json -Compress
}finally{
 if($nextProvider){Set-Item -Path Function:script:New-AuthWireLifecyclePoll -Value $nextProvider}
 if($rsa){$rsa.Dispose()};if($key){$key.Delete();$key.Dispose()}
 if($root -and (Test-Path $root)){Remove-Item -LiteralPath $root -Recurse -Force}
}
