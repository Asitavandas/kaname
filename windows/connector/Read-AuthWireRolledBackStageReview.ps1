#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$ConnectorRoot,
    [Parameter(Mandatory=$true)][guid]$StageJobId,
    [Parameter(Mandatory=$true)][guid]$RollbackJobId
)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Set-StrictMode -Version 2
$key=$null
$rsa=$null
$pins=$null
try {
    . (Join-Path $ConnectorRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
    $configPath=Join-Path $ConnectorRoot 'service.json'
    $config=ConvertFrom-AuthWireCandidateJson (Read-AuthWireCandidateBytes $configPath 16384)
    if($ConnectorRoot -cne $config.RootPath -or $StageJobId -eq $RollbackJobId -or
       [guid]::Empty -in @($StageJobId,$RollbackJobId)){throw 'STAGE_ROLLOVER_INPUT_REJECTED'}
    $signature=Get-AuthenticodeSignature -LiteralPath $PSCommandPath
    if($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -cne $config.PublisherThumbprint){
        throw 'STAGE_ROLLOVER_PUBLISHER_REJECTED'
    }
    $binding=@{}
    foreach($property in $config.Binding.PSObject.Properties){$binding[$property.Name]=$property.Value}
    foreach($file in @(
        'Compare-AuthWireSigningKeyAcl.ps1','ConnectorChannelTypes.ps1','ConnectorChannelKey.ps1',
        'New-AuthWireConnectorHealthProof.ps1','Invoke-AuthWireConnectorProbeJob.ps1',
        'Invoke-AuthWireCandidateJob.ps1','DeploymentScope.ps1','Invoke-AuthWireScopeJob.ps1',
        'CombinedCandidateContent.ps1','Invoke-AuthWireCombinedJob.ps1','CombinedDeploymentScope.ps1',
        'Invoke-AuthWireCombinedScopeJob.ps1','SysvolInventory.ps1','CombinedStagingPreview.ps1',
        'StagingFilesystem.ps1','StagingWritePreclaim.ps1','StagingWriteTransport.ps1',
        'StagingWriteConsumption.ps1','StagingWriteProcess.ps1','StagingWriteExecution.ps1',
        'StagingWriteResult.ps1','StagingWriteCycle.ps1','StagingRollbackEvidence.ps1',
        'StagingRollbackAuthorization.ps1','StagingRollbackExecution.ps1','StagingRollbackResult.ps1',
        'StagingWritePollRecord.ps1','StagingWriteLifecycle.ps1')){
        . (Join-Path $ConnectorRoot $file)
    }
    Initialize-AuthWireStagingFilesystemTypes
    Initialize-AuthWireWriteTransportTypes
    $key=[Security.Cryptography.CngKey]::Open($config.KeyName,
        [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider,
        [Security.Cryptography.CngKeyOpenOptions]::MachineKey)
    $rsa=[Security.Cryptography.RSACng]::new($key)
    $keyPath=Join-Path (Join-Path $env:ProgramData 'Microsoft\Crypto\Keys') $key.UniqueName
    Assert-AuthWireChannelPath $keyPath
    if(-not (Compare-AuthWireSigningKeyAcl $config.ExpectedKeySddl (Get-Acl -LiteralPath $keyPath).Sddl).AclEquivalent){
        throw 'STAGE_ROLLOVER_CHANNEL_KEY_ACL_CHANGED'
    }
    # Reuse identity and non-exportable channel-key validation without sending a request.
    $null=New-AuthWireConnectorPollProof -Binding $binding -ChannelKey $rsa
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        if($identity.User.Value -cne $binding.service_sid -or
           ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){
            throw 'STAGE_ROLLOVER_SERVICE_IDENTITY_REQUIRED'
        }
    } finally { $identity.Dispose() }
    $root=Get-AuthWireStagingWriteJournalRoot $binding
    $life=Get-AuthWireWriteLifecyclePath $root $binding
    $baseline=Read-AuthWireLifecycleBaseline $root $binding $rsa
    # Archived cycles are immutable. Read only that chain and the requested
    # predecessors, independently of the writer's current active cycle.
    $archives=Read-AuthWireHistoryArchives $root $life $baseline $binding $rsa
    $stageId=$StageJobId.ToString('D')
    $rollbackId=$RollbackJobId.ToString('D')
    $stages=@($archives.States|Where-Object {$null -ne $_.Offer -and $_.Offer.job_id -ceq $stageId})
    $rollbacks=@($archives.States|Where-Object {$null -ne $_.Offer -and $_.Offer.job_id -ceq $rollbackId})
    if($stages.Count -ne 1 -or $rollbacks.Count -ne 1 -or [int]$stages[0].Slot -ge [int]$rollbacks[0].Slot){
        throw 'STAGE_ROLLOVER_PREDECESSORS_REJECTED'
    }
    $stage=$stages[0];$rollback=$rollbacks[0]
    $target=$stage.Offer.target.scope_target
    if($stage.Offer.operation -cne 'combined.filesystem.stage.v1' -or
       $rollback.Offer.operation -cne 'combined.filesystem.rollback.v1' -or
       $rollback.Offer.target.stage_receipt.stage_job_id -cne $stageId -or
       (Get-AuthWireWriteHash $rollback.Offer.target.scope_target) -cne (Get-AuthWireWriteHash $target)){
        throw 'STAGE_ROLLOVER_ASSOCIATION_REJECTED'
    }
    function ArchivedCycleArea($State){
        $index=[int][Math]::Ceiling([int]$State.Slot / 64.0)
        return (Join-Path $life ('history-archives\'+$index.ToString('D6')+'\cycles'))
    }
    $pins=[AuthWire.Staging.TreeLeaseV1]::new()
    $lockPath=Join-Path $root ('gpo-'+$target.gpo_id+'.json')
    $pins.PinAncestors($root)
    $pins.PinFile($lockPath)
    $lockRecord=Read-AuthWireStagingJournal $lockPath
    Assert-AuthWireCandidateFields $lockRecord @('format','job_id','intent_sha256')
    if($lockRecord.format -cne 'AuthWireWriteGpoLockV1' -or $lockRecord.job_id -cne $stageId -or
       $lockRecord.intent_sha256 -cne $stage.Offer.intent_sha256){throw 'STAGE_ROLLOVER_LOCK_CHANGED'}
    $staged=Read-AuthWireLifecycleCompletion $root (ArchivedCycleArea $stage) $stage $binding $rsa
    $rolled=Read-AuthWireLifecycleCompletion $root (ArchivedCycleArea $rollback) $rollback $binding $rsa
    if($staged.outcome -cne 'staged' -or $rolled.outcome -cne 'rolled_back'){
        throw 'STAGE_ROLLOVER_TERMINAL_OUTCOMES_REQUIRED'
    }
    Assert-AuthWireNoActiveStage $root $stageId
    Assert-AuthWireNoActiveRollback $root $rollbackId
    $origin=Read-AuthWireRollbackOriginEvidenceAt $rollback.Offer $binding $rollback.Started.release_id $rsa $rollback.Response.received_at
    Import-Module ActiveDirectory
    Import-Module GroupPolicy
    $fresh=Get-AuthWireCombinedStagingPreview $target $binding $config.PublisherThumbprint $config.BaseUrl
    $p=$fresh.Preview
    $now=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if($p.baseline_inventory_sha256 -cne $origin.Intent.baseline_sha256 -or
       $p.relative_destination -cne $origin.Intent.relative_destination -or
       $p.gpo_id -cne $target.gpo_id -or $p.manifest_sha256 -cne $target.manifest_sha256 -or
       $p.checked_at -gt $now -or $p.expires_at -le $now -or
       $p.read_only -ne $true -or $p.can_apply_gpo -ne $false -or $p.can_stage -ne $false){
        throw 'STAGE_ROLLOVER_CURRENT_BASELINE_CHANGED'
    }
    $body=[pscustomobject][ordered]@{
        format='AuthWireRolledBackStageReviewV1'
        binding_scope=(Get-AuthWireJobScope $binding); gpo_id=$target.gpo_id; candidate_id=$target.candidate_id
        stage_job_id=$stageId; rollback_job_id=$rollbackId; stage_slot=$stage.Slot; rollback_slot=$rollback.Slot
        stage_result_sha256=$staged.result_body_sha256; rollback_result_sha256=$rolled.result_body_sha256
        stage_ack_sha256=$staged.ack_sha256; rollback_ack_sha256=$rolled.ack_sha256
        lock_sha256=(Get-AuthWireWriteHash $lockRecord); history_head_sha256=$archives.Head
        manifest_sha256=$target.manifest_sha256; target_sids_sha256=$target.target_sids_sha256; target_count=$target.target_count
        baseline_inventory_sha256=$p.baseline_inventory_sha256; fresh_preview_sha256=$fresh.PreviewSha256
        observed_at=$now; read_only=$true; lock_retained=$true; can_stage=$false; can_apply_gpo=$false
    }
    $raw=[Text.UTF8Encoding]::new($false,$true).GetBytes(($body|ConvertTo-Json -Depth 8 -Compress))
    $hash=Get-AuthWireJobHash $raw
    $frame=[Text.Encoding]::ASCII.GetBytes("AUTHWIRE-ROLLED-BACK-STAGE-REVIEW-V1`n"+$hash+"`n")
    [pscustomobject][ordered]@{
        format='AuthWireRolledBackStageReviewProofV1'
        body_base64=[Convert]::ToBase64String($raw); body_sha256=$hash
        signature=[Convert]::ToBase64String($rsa.SignData($frame,[Security.Cryptography.HashAlgorithmName]::SHA256,
            [Security.Cryptography.RSASignaturePadding]::Pkcs1))
    }|ConvertTo-Json -Compress
} finally {
    if($pins){$pins.Dispose()}
    if($rsa){$rsa.Dispose()}
    if($key){$key.Dispose()}
}
