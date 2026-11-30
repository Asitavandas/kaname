# Read-only activation scope. No GPO/link/ACL/endpoint writer or grant consumer.
Set-StrictMode -Version 2

function Split-AuthWireActivationDn([string]$Dn){
 if([string]::IsNullOrWhiteSpace($Dn) -or $Dn.Length -gt 4096 -or $Dn.IndexOf([char]0) -ge 0 -or $Dn.Contains('"')){throw 'ACTIVATION_DN_REJECTED'}
 $parts=@();$start=0
 for($i=0;$i -lt $Dn.Length;$i++){
  if($Dn[$i] -eq '\'){$i++;if($i -ge $Dn.Length){throw 'ACTIVATION_DN_REJECTED'};continue}
  if($Dn[$i] -eq ','){$parts+=,$Dn.Substring($start,$i-$start);$start=$i+1}
 }
 $parts+=,$Dn.Substring($start)
 foreach($p in $parts){if($p -cnotmatch '\A(?:CN|OU|DC)=[^\r\n]+\z' -or $p.Contains('+')){throw 'ACTIVATION_DN_REJECTED'}}
 return ,$parts
}
function Get-AuthWireActivationParents([string]$Dn,[string]$DomainDn){
 $parts=Split-AuthWireActivationDn $Dn;$domain=Split-AuthWireActivationDn $DomainDn
 if($domain.Count -lt 2 -or @($domain|Where-Object {$_ -cnotmatch '\ADC='}).Count -ne 0 -or $parts.Count -le $domain.Count -or
    (($parts[($parts.Count-$domain.Count)..($parts.Count-1)] -join ',') -ine $DomainDn)){throw 'ACTIVATION_DOMAIN_REJECTED'}
 if($parts.Count-$domain.Count -gt 32){throw 'ACTIVATION_DIRECTORY_LIMIT'}
 return ,@(for($i=1;$i -le $parts.Count-$domain.Count;$i++){($parts[$i..($parts.Count-1)] -join ',')})
}

function Assert-AuthWireStagedActivationScopeRequest($Request){
 Assert-AuthWireCandidateFields $Request @('format','target','stage_job_id','stage_result_sha256','staged_tree_sha256','baseline_inventory_sha256')
 if($Request.format -cne 'AuthWireStagedGpoActivationScopeRequestV1'){throw 'ACTIVATION_STAGE_REQUEST_REJECTED'}
 Assert-AuthWireCandidateGuid $Request.stage_job_id
 Assert-AuthWireCombinedScopeTarget $Request.target
 foreach($name in @('stage_result_sha256','staged_tree_sha256','baseline_inventory_sha256')){
  if($Request.$name -isnot [string] -or $Request.$name -cnotmatch '\A[0-9a-f]{64}\z'){throw 'ACTIVATION_STAGE_REQUEST_REJECTED'}
 }
}

function Get-AuthWireStagedActivationInventory([string]$Root,$Stage){
 $t=$Stage.target
 $relative='Machine/AuthWire-'+([guid]$t.plan_id).ToString('N')+'-v'+$t.plan_version+'-'+$t.manifest_sha256
 $parents=[AuthWire.Staging.TreeLeaseV1]::new();$tree=$null
 try{
  Add-AuthWireStagingGpoPins $parents $Root $Root
  Add-AuthWireStagingGpoPins $parents (Join-Path $Root 'Machine') $Root
  $tree=[AuthWire.Staging.TreeLeaseV1]::Tree((Join-Path $Root $relative.Replace('/','\')),$false)
  $rows=Get-AuthWireStagingFilesystemRows $tree
  $treeHash=Get-AuthWireStagingFilesystemDigest $rows
  if($rows.Count -ne 23 -or $treeHash -cne $Stage.staged_tree_sha256){throw 'ACTIVATION_STAGE_TREE_CHANGED'}
  $manifest=@($rows|Where-Object {$_.Path -ceq 'signed-manifest.json' -and $_.Kind -ceq 'file'})
  if($manifest.Count -ne 1 -or $manifest[0].Sha256 -cne $t.manifest_sha256){throw 'ACTIVATION_STAGE_MANIFEST_CHANGED'}
  $all=Get-AuthWireSysvolInventory $Root
  $outside=@($all.Entries|Where-Object {$_.Path -cne $relative -and -not $_.Path.StartsWith($relative+'/',[StringComparison]::Ordinal)})
  $baseline=Get-AuthWireScopeDataHash $outside
  if($outside.Count -ne 5 -or $baseline -cne $Stage.baseline_inventory_sha256){throw 'ACTIVATION_STAGE_BASELINE_CHANGED'}
  return [pscustomobject][ordered]@{tree_sha256=$treeHash;baseline_inventory_sha256=$baseline}
 }finally{if($tree){$tree.Dispose()};$parents.Dispose()}
}

function Get-AuthWireActivationInventory($Context,[hashtable]$Binding,$Directory,$Stage){
 if($null -eq $Stage){return @(Get-AuthWireCombinedSysvolTree $Context.Approval $Context.NetworkTarget $Binding)}
 $root='\\'+$Directory.pdc+'\SYSVOL\'+$Stage.target.domain+'\Policies\{'+$Stage.target.gpo_id+'}'
 return (Get-AuthWireStagedActivationInventory $root $Stage)
}

function Add-AuthWireStagedActivationBinding($Body,$Stage){
 if($Body.target_sha256 -cne (Get-AuthWireCombinedScopeTargetHash $Stage.target)){throw 'ACTIVATION_STAGE_TARGET_CHANGED'}
 $Body.format='AuthWireStagedGpoActivationScopeV1'
 $Body|Add-Member -NotePropertyName stage -NotePropertyValue ([pscustomobject][ordered]@{
  stage_job_id=$Stage.stage_job_id;stage_result_sha256=$Stage.stage_result_sha256
  staged_tree_sha256=$Stage.staged_tree_sha256;baseline_inventory_sha256=$Stage.baseline_inventory_sha256
 })
 if($Body.target_count -ne 1 -or $Body.proposed_link.kind -cne 'organizationalUnit'){
  $Body.blockers+=,'ACTIVATION_SINGLE_COMPUTER_OU_REQUIRED'
 }
 return $Body
}
function New-AuthWireGpoActivationScopeCore {
 param($Target,[hashtable]$Binding,[string]$ProtectedGpoId,[string]$DomainDn,
       [object[]]$Computers,[object[]]$Containers,[string]$ScopeObservationsSha256,[long]$ObservedAt)
 Assert-AuthWireCombinedScopeTarget $Target
 Assert-AuthWireCandidateGuid $ProtectedGpoId
 $expectedDomainDn=(@($Target.domain.Split('.')|ForEach-Object {'DC='+$_}) -join ',')
 if($DomainDn -ine $expectedDomainDn){throw 'ACTIVATION_DOMAIN_REJECTED'}
 if($ProtectedGpoId -ceq $Target.gpo_id -or $ScopeObservationsSha256 -cnotmatch '\A[0-9a-f]{64}\z' -or $ObservedAt -lt 1 -or $ObservedAt -ge 1099511627686){throw 'ACTIVATION_SCOPE_REJECTED'}
 if($Computers.Count -ne $Target.target_count -or $Computers.Count -lt 1 -or $Computers.Count -gt 512 -or $Containers.Count -lt 1 -or $Containers.Count -gt 128){throw 'ACTIVATION_DIRECTORY_LIMIT'}
 $nodes=@{};$nodeGuids=@{}
 foreach($n in $Containers){
  Assert-AuthWireCandidateFields $n @('dn','guid','kind','gp_options','gp_link_sha256')
  $null=Split-AuthWireActivationDn $n.dn;Assert-AuthWireCandidateGuid $n.guid
  if($nodes.ContainsKey($n.dn) -or $nodeGuids.ContainsKey($n.guid) -or $n.kind -cnotin @('container','organizationalUnit','domainDNS') -or
     ($n.gp_options -isnot [int] -and $n.gp_options -isnot [long]) -or $n.gp_options -notin @(0,1) -or $n.gp_link_sha256 -cnotmatch '\A[0-9a-f]{64}\z'){throw 'ACTIVATION_CONTAINER_REJECTED'}
  if(($n.dn -ieq $DomainDn) -ne ($n.kind -ceq 'domainDNS') -or ($n.kind -ceq 'container' -and $n.gp_options -ne 0)){throw 'ACTIVATION_CONTAINER_REJECTED'}
  if(($n.kind -ceq 'organizationalUnit' -and $n.dn -cnotmatch '\AOU=') -or ($n.kind -ceq 'container' -and $n.dn -cnotmatch '\ACN=')){throw 'ACTIVATION_CONTAINER_REJECTED'}
  $nodes[$n.dn]=$n;$nodeGuids[$n.guid]=$true
 }
 if(-not $nodes.ContainsKey($DomainDn)){throw 'ACTIVATION_DOMAIN_REJECTED'}
 $sids=@{};$guids=@{};$dns=@{};$chains=@();$used=@{}
 $domainSid=$Binding.service_sid.Substring(0,$Binding.service_sid.LastIndexOf('-'))
 foreach($c in $Computers){
  Assert-AuthWireCandidateFields $c @('sid','guid','name','dn')
  Assert-AuthWireCandidateGuid $c.guid
  if($c.sid -cnotmatch ('\A'+[regex]::Escape($domainSid)+'-[1-9][0-9]{0,9}\z') -or $sids.ContainsKey($c.sid) -or $guids.ContainsKey($c.guid) -or
     $dns.ContainsKey($c.dn) -or $c.name -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9-]{0,14}\z'){throw 'ACTIVATION_COMPUTER_REJECTED'}
  $sids[$c.sid]=$true;$guids[$c.guid]=$true;$dns[$c.dn]=$true
  $chain=Get-AuthWireActivationParents $c.dn $DomainDn
  foreach($dn in $chain){if(-not $nodes.ContainsKey($dn)){throw 'ACTIVATION_CONTAINER_MISSING'};$used[$dn]=$true}
  $chains+=,[pscustomobject]@{Computer=$c;Parents=$chain}
 }
 if($used.Count -ne $nodes.Count -or (Get-AuthWireScopeSidHash @($sids.Keys)) -cne $Target.target_sids_sha256){throw 'ACTIVATION_TARGETS_CHANGED'}
 $common=$null
 foreach($dn in $chains[0].Parents){
  if($nodes[$dn].kind -ceq 'container'){continue}
  $covers=$true;foreach($chain in $chains){if($chain.Parents -inotcontains $dn){$covers=$false;break}}
  if($covers){$common=$nodes[$dn];break}
 }
 if($null -eq $common){throw 'ACTIVATION_LINK_TARGET_MISSING'}
 $blocked=@()
 foreach($chain in $chains){foreach($dn in $chain.Parents){
  if($dn -ieq $common.dn){break}
  if($nodes[$dn].gp_options -eq 1){$blocked+=,$chain.Computer.sid;break}
 }}
 $blockers=@('GPO_ACTIVATION_WRITER_UNAVAILABLE','GPO_LINK_APPROVAL_REQUIRED','GPO_LINK_PERMISSION_UNVERIFIED','ENDPOINT_APPLICATION_ADAPTER_UNAVAILABLE','ENDPOINT_ACCEPTANCE_PENDING')
 if($blocked.Count){$blockers+=,'INHERITANCE_BLOCK_REQUIRES_NARROWER_LINKS'}
 $sortedComputers=@($Computers|Sort-Object sid -CaseSensitive)
 $sortedContainers=@($Containers|Sort-Object dn -CaseSensitive)
 return [pscustomobject][ordered]@{
  format='AuthWireGpoActivationScopeV1';binding_scope=(Get-AuthWireJobScope $Binding)
  target_sha256=(Get-AuthWireCombinedScopeTargetHash $Target);gpo_id=$Target.gpo_id;protected_gpo_id=$ProtectedGpoId
  group_sid=$Target.group_sid;target_count=$Target.target_count;target_sids_sha256=$Target.target_sids_sha256
  domain_dn=$DomainDn;computers=$sortedComputers;containers=$sortedContainers
  proposed_link=[pscustomobject][ordered]@{dn=$common.dn;guid=$common.guid;kind=$common.kind;target_count=$Computers.Count;enforced=$false}
  inheritance_blocked_sids=@($blocked|Sort-Object -CaseSensitive)
  scope_observations_sha256=$ScopeObservationsSha256;observed_at=$ObservedAt;expires_at=($ObservedAt+90)
  blockers=$blockers;read_only=$true;can_link=$false;can_apply_gpo=$false;endpoint_configuration_changed=$false
 }
}
function Get-AuthWireGpoActivationDirectory($Approval,$Data,[hashtable]$Binding){
 $domain=Get-ADDomain -Identity $Approval.domain -Server $Approval.domain -ErrorAction Stop
 $server=[string]$domain.PDCEmulator;$domainDn=[string]$domain.DistinguishedName
 if($domain.DNSRoot -cne $Approval.domain -or $domain.DomainSID.Value -cne $Binding.service_sid.Substring(0,$Binding.service_sid.LastIndexOf('-')) -or
    $server -cnotmatch '\A[a-z0-9.-]{1,253}\z' -or -not $server.EndsWith('.'+$Approval.domain,[StringComparison]::Ordinal)){throw 'ACTIVATION_DOMAIN_REJECTED'}
 $computers=@();$nodes=@{}
 foreach($row in $Data.Computers){
  $c=Get-ADComputer -Identity ([guid]$row.Guid) -Server $server -Properties Enabled -ErrorAction Stop
  if($c.SID.Value -cne $row.Sid -or $c.ObjectGUID.ToString('D') -cne $row.Guid -or -not $c.Enabled){throw 'ACTIVATION_TARGETS_CHANGED'}
  $computers+=,[pscustomobject][ordered]@{sid=$c.SID.Value;guid=$c.ObjectGUID.ToString('D');name=$c.Name;dn=$c.DistinguishedName}
  foreach($dn in (Get-AuthWireActivationParents $c.DistinguishedName $domainDn)){
   if($nodes.ContainsKey($dn)){continue};if($nodes.Count -ge 128){throw 'ACTIVATION_DIRECTORY_LIMIT'}
   $n=Get-ADObject -Identity $dn -Server $server -Properties gPOptions,gPLink -ErrorAction Stop
   if($n.DistinguishedName -ine $dn){throw 'ACTIVATION_CONTAINER_REJECTED'}
   $options=0;if($null -ne $n.gPOptions){$values=@($n.gPOptions);if($values.Count -ne 1){throw 'ACTIVATION_CONTAINER_REJECTED'};$options=[int]$values[0]}
   $links='';if($null -ne $n.gPLink){$values=@($n.gPLink);if($values.Count -ne 1 -or ([string]$values[0]).Length -gt 65536){throw 'ACTIVATION_CONTAINER_REJECTED'};$links=[string]$values[0]}
   $nodes[$dn]=[pscustomobject][ordered]@{dn=$n.DistinguishedName;guid=$n.ObjectGUID.ToString('D');kind=$n.ObjectClass;gp_options=$options;gp_link_sha256=(Get-AuthWireCandidateHash ([Text.UTF8Encoding]::new($false,$true).GetBytes($links)))}
  }
 }
 return [pscustomobject][ordered]@{domain_dn=$domainDn;pdc=$server;computers=@($computers|Sort-Object sid -CaseSensitive);containers=@($nodes.Values|Sort-Object dn -CaseSensitive)}
}
function Get-AuthWireGpoActivationScope {
 param($Target,[hashtable]$Binding,[string]$PublisherThumbprint,[string]$BaseUrl,$Stage)
 $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
 try{if($identity.User.Value -cne $Binding.service_sid -or -not $identity.IsAuthenticated -or ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'ACTIVATION_SERVICE_IDENTITY_REQUIRED'}}finally{$identity.Dispose()}
 $started=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
 $context=Get-AuthWireCombinedScopeContext $Target $Binding $PublisherThumbprint $BaseUrl
 $one=Get-AuthWireScopeData $context.Approval $context.NetworkTarget $Binding
 $null=Test-AuthWireScopeData $one $context.Approval $context.NetworkTarget $Binding
 $directoryOne=Get-AuthWireGpoActivationDirectory $context.Approval $one $Binding
 $treeOne=@(Get-AuthWireActivationInventory $context $Binding $directoryOne $Stage)
 $two=Get-AuthWireScopeData $context.Approval $context.NetworkTarget $Binding
 $null=Test-AuthWireScopeData $two $context.Approval $context.NetworkTarget $Binding
 $directoryTwo=Get-AuthWireGpoActivationDirectory $context.Approval $two $Binding
 $treeTwo=@(Get-AuthWireActivationInventory $context $Binding $directoryTwo $Stage)
 $lastContext=Get-AuthWireCombinedScopeContext $Target $Binding $PublisherThumbprint $BaseUrl
 $hash=Get-AuthWireScopeDataHash ([pscustomobject][ordered]@{scope=$one;sysvol=$treeOne;directory=$directoryOne;context=$context})
 if($hash -cne (Get-AuthWireScopeDataHash ([pscustomobject][ordered]@{scope=$two;sysvol=$treeTwo;directory=$directoryTwo;context=$lastContext})) -or [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -ge $started+90){throw 'ACTIVATION_OBSERVATIONS_CHANGED'}
 # The deadline begins before all observations, never after a slow directory read.
 $body=New-AuthWireGpoActivationScopeCore $Target $Binding $context.Approval.protected_gpo_id $directoryTwo.domain_dn $directoryTwo.computers $directoryTwo.containers $hash $started
 if($null -ne $Stage){return (Add-AuthWireStagedActivationBinding $body $Stage)}
 return $body
}
function New-AuthWireGpoActivationScopeProof($Body,[Security.Cryptography.RSACng]$Key){
 $raw=[Text.UTF8Encoding]::new($false,$true).GetBytes(($Body|ConvertTo-Json -Depth 12 -Compress))
 if($raw.Length -gt 65536){throw 'ACTIVATION_PROOF_LIMIT'}
 $hash=Get-AuthWireCandidateHash $raw
 $purpose='AUTHWIRE-GPO-ACTIVATION-SCOPE-V1';$format='AuthWireGpoActivationScopeProofV1'
 if($Body.format -ceq 'AuthWireStagedGpoActivationScopeV1'){
  $purpose='AUTHWIRE-STAGED-GPO-ACTIVATION-SCOPE-V1';$format='AuthWireStagedGpoActivationScopeProofV1'
 }
 $frame=[Text.Encoding]::ASCII.GetBytes($purpose+"`n"+$hash+"`n")
 return [pscustomobject][ordered]@{format=$format;body_base64=[Convert]::ToBase64String($raw);body_sha256=$hash;signature=[Convert]::ToBase64String($Key.SignData($frame,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1))}
}
