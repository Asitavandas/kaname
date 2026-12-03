#Requires -Version 5.1
param([switch]$RunServiceLoop, $Config, [hashtable]$Binding,
 [Threading.EventWaitHandle]$StopEvent)
Set-StrictMode -Version 2

function Get-AuthWireDirectoryAttribute($Entry, [string]$Name, [type]$Type) {
 $attribute = $Entry.Attributes[$Name]
 if ($null -eq $attribute -or $attribute.Count -eq 0) { throw 'DIRECTORY_ATTRIBUTE_REQUIRED' }
 return ,$attribute.GetValues($Type)
}

function Get-AuthWireDirectoryNumber($Entry, [string]$Name, [long]$Maximum) {
 $values = Get-AuthWireDirectoryAttribute $Entry $Name ([string])
 $number = 0L
 if ($values.Count -ne 1 -or $values[0] -cnotmatch '\A[0-9]{1,20}\z' -or
     -not [long]::TryParse($values[0], [ref]$number) -or $number -gt $Maximum) {
  throw 'DIRECTORY_ATTRIBUTE_INVALID'
 }
 return $number
}

function Read-AuthWireConnectorAccount($Target) {
 $domain = $Target.domain
 $dc = $Target.dc_fqdn
 $guid = [guid]::Empty
 $identity = $Target.object_guid
 $dns = '\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\z'
 if ($domain -isnot [string] -or $domain.Length -gt 253 -or $domain -cnotmatch $dns -or
     $dc -isnot [string] -or $dc.Length -gt 253 -or $dc -cnotmatch $dns -or
     -not $dc.EndsWith('.' + $domain, [StringComparison]::Ordinal) -or
     $identity -isnot [string] -or -not [guid]::TryParseExact($identity, 'D', [ref]$guid) -or
     $guid -eq [guid]::Empty -or $guid.ToString('D') -cne $identity) {
  throw 'DIRECTORY_TARGET_INVALID'
 }
 Add-Type -AssemblyName System.DirectoryServices.Protocols
 $base = (($domain.Split('.') | ForEach-Object { 'DC=' + $_ }) -join ',')
 $binaryGuid = -join ($guid.ToByteArray() | ForEach-Object { '\' + $_.ToString('x2') })
 $filter = '(&(objectGUID=' + $binaryGuid + ')(objectClass=user))'
 $identifier = [DirectoryServices.Protocols.LdapDirectoryIdentifier]::new($dc, 389, $true, $false)
 $connection = [DirectoryServices.Protocols.LdapConnection]::new($identifier)
 $limit = [TimeSpan]::FromMilliseconds(1250)
 try {
  $connection.AutoBind = $false
  $connection.AuthType = [DirectoryServices.Protocols.AuthType]::Kerberos
  $connection.SessionOptions.ProtocolVersion = 3
  $connection.SessionOptions.ReferralChasing = [DirectoryServices.Protocols.ReferralChasingOptions]::None
  $connection.SessionOptions.Signing = $true
  $connection.SessionOptions.Sealing = $true
  $connection.Timeout = [TimeSpan]::FromMilliseconds(1800)
  $connection.Bind()
  $query = [DirectoryServices.Protocols.SearchRequest]::new($base, $filter,
      [DirectoryServices.Protocols.SearchScope]::Subtree, [string[]]@('objectGUID'))
  $query.SizeLimit = 2
  $null = $query.Controls.Add([DirectoryServices.Protocols.DirectoryControl]::new('1.2.840.113556.1.4.1339', $null, $true, $true))
  $found = $connection.SendRequest($query, $limit)
  if ($found.References.Count -ne 0) { throw 'DIRECTORY_REFERRAL_REJECTED' }
  if ($found.Entries.Count -eq 0) { return $null }
  if ($found.Entries.Count -ne 1) { throw 'DIRECTORY_ACCOUNT_AMBIGUOUS' }
  $dn = $found.Entries[0].DistinguishedName
  if (-not $dn.EndsWith(',' + $base, [StringComparison]::OrdinalIgnoreCase)) { throw 'DIRECTORY_SCOPE_REJECTED' }
  $names = [string[]]@('objectGUID','objectSid','objectClass','userAccountControl',
      'msDS-User-Account-Control-Computed','accountExpires','primaryGroupID','tokenGroups')
  $query = [DirectoryServices.Protocols.SearchRequest]::new($dn, $filter,
      [DirectoryServices.Protocols.SearchScope]::Base, $names)
  $found = $connection.SendRequest($query, $limit)
  if ($found.References.Count -ne 0 -or $found.Entries.Count -ne 1) { throw 'DIRECTORY_ACCOUNT_CHANGED' }
  $entry = $found.Entries[0]
  if ($entry.DistinguishedName -ine $dn -or
      @($entry.Attributes.AttributeNames | Where-Object { $_ -imatch '^tokenGroups;' }).Count -ne 0) {
   throw 'DIRECTORY_ACCOUNT_CHANGED'
  }
  $guids = Get-AuthWireDirectoryAttribute $entry objectGUID ([byte[]])
  $sids = Get-AuthWireDirectoryAttribute $entry objectSid ([byte[]])
  if ($guids.Count -ne 1 -or $guids[0].Length -ne 16 -or [guid]::new($guids[0]) -ne $guid -or $sids.Count -ne 1) {
   throw 'DIRECTORY_IDENTITY_INVALID'
  }
  $sid = [Security.Principal.SecurityIdentifier]::new($sids[0], 0)
  if ($null -eq $sid.AccountDomainSid) { throw 'DIRECTORY_IDENTITY_INVALID' }
  $classes = Get-AuthWireDirectoryAttribute $entry objectClass ([string])
  $flags = Get-AuthWireDirectoryNumber $entry userAccountControl ([uint32]::MaxValue)
  $computed = Get-AuthWireDirectoryNumber $entry msDS-User-Account-Control-Computed ([uint32]::MaxValue)
  $expiry = Get-AuthWireDirectoryNumber $entry accountExpires ([long]::MaxValue)
  $primary = Get-AuthWireDirectoryNumber $entry primaryGroupID ([uint32]::MaxValue)
  $tokens = Get-AuthWireDirectoryAttribute $entry tokenGroups ([byte[]])
  if ($tokens.Count -gt 256 -or 'user' -notin $classes) { throw 'DIRECTORY_MEMBERSHIP_INVALID' }
  if ('computer' -in $classes) {
   if (-not ($flags -band 0x3000)) { throw 'DIRECTORY_IDENTITY_INVALID' }
   $kind = 'computer'
  } else {
   if (-not ($flags -band 0x200) -or ($flags -band 0x3800)) { throw 'DIRECTORY_IDENTITY_INVALID' }
   $kind = 'user'
  }
  $groups = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
  foreach ($token in $tokens) {
   if (-not $groups.Add([Security.Principal.SecurityIdentifier]::new($token, 0).Value)) {
    throw 'DIRECTORY_MEMBERSHIP_INVALID'
   }
  }
  if (-not $groups.Contains($sid.AccountDomainSid.Value + '-' + $primary)) { throw 'DIRECTORY_MEMBERSHIP_INVALID' }
  return @{
   domain = $domain
   object_guid = $identity
   sid = $sid.Value
   kind = $kind
   enabled = -not ($flags -band 2) -and -not ($computed -band 0x10) -and
        ($expiry -eq 0 -or $expiry -eq [long]::MaxValue -or $expiry -gt [DateTime]::UtcNow.ToFileTimeUtc())
   security_group_sids = @($groups | Sort-Object)
   distinguished_name = $dn
  }
 } finally {
  $connection.Dispose()
 }
}

function Send-AuthWireDirectoryProof($BaseUrl, [hashtable]$Binding,
    [Security.Cryptography.RSACng]$ChannelKey, [ValidateSet('POLL','RESULT')][string]$Kind, [hashtable]$Value) {
 $proof = New-AuthWireConnectorPollProof -Binding $Binding -ChannelKey $ChannelKey
 $fields = [Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($proof.frame)).Split([char]10)
 $path = '/api/connector/v1/directory/' + $Kind.ToLowerInvariant()
 $body = [Text.UTF8Encoding]::new($false, $true).GetBytes(($Value | ConvertTo-Json -Depth 5 -Compress))
 if ($body.Length -gt 21000) { throw 'DIRECTORY_PROOF_BODY_LIMIT' }
 $prefix = 'AUTHWIRE-DIRECTORY-JOB-' + $Kind + '-V1'
 $signedFields = @($prefix) + @($fields[1..13]) + @((Get-AuthWireJobHash $body), 'POST', $path)
 $frame = [Text.Encoding]::ASCII.GetBytes(($signedFields -join "`n") + "`n")
 $signature = $ChannelKey.SignData($frame, [Security.Cryptography.HashAlgorithmName]::SHA256,
       [Security.Cryptography.RSASignaturePadding]::Pkcs1)
 $envelope = @{
  frame = [Convert]::ToBase64String($frame)
  payload = [Convert]::ToBase64String($body)
  signature = [Convert]::ToBase64String($signature)
 }
 Initialize-AuthWireChannelTypes
 $raw = [AuthWire.Connector.ChannelTypesV1]::Post($BaseUrl, $Binding.appliance_fqdn,
      $Binding.appliance_tls_sha256, $path, ($envelope | ConvertTo-Json -Compress))
 $reply = ConvertFrom-AuthWireCandidateJson ([Text.UTF8Encoding]::new($false, $true).GetBytes($raw))
 if ($reply.request_id -cne $fields[10]) { throw 'DIRECTORY_REPLY_REJECTED' }
 return $reply
}

function Invoke-AuthWireConnectorDirectoryCycle($BaseUrl, [hashtable]$Binding, [Security.Cryptography.RSACng]$ChannelKey) {
 $reply = Send-AuthWireDirectoryProof $BaseUrl $Binding $ChannelKey POLL @{operation='directory.account.lookup.v1'}
 Assert-AuthWireCandidateFields $reply @('request_id','target')
 $target = $reply.target
 if ($null -eq $target) { return }
 Assert-AuthWireCandidateFields $target @('id','lease','domain','dc_fqdn','object_guid','deadline_ms')
 $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
 if (-not (Test-AuthWireJobGuid $target.id) -or $target.lease -isnot [string] -or
     $target.lease -cnotmatch '\A[0-9a-f]{64}\z' -or $target.domain -isnot [string] -or
     -not $Binding.host_fqdn.EndsWith('.' + $target.domain, [StringComparison]::Ordinal) -or
     $target.deadline_ms -isnot [long] -or $target.deadline_ms -le $now -or $target.deadline_ms -gt $now + 5000) {
  throw 'DIRECTORY_TARGET_INVALID'
 }
 $account = $null
 try {
  $account = Read-AuthWireConnectorAccount $target
  $status = 'ok'
 } catch {
  $status = 'unavailable'
 }
 if ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge $target.deadline_ms) { return }
 $result = Send-AuthWireDirectoryProof $BaseUrl $Binding $ChannelKey RESULT @{
  id = $target.id; lease = $target.lease; status = $status; account = $account
 }
 Assert-AuthWireCandidateFields $result @('request_id','accepted')
 if ($result.accepted -isnot [bool] -or -not $result.accepted) { throw 'DIRECTORY_RECEIPT_REJECTED' }
}

if ($RunServiceLoop) {
 $ErrorActionPreference = 'Stop'
 if ($null -eq $StopEvent -or $null -eq $Binding -or $null -eq $Config) { throw 'DIRECTORY_WORKER_CONFIG_REQUIRED' }
 foreach ($file in @('Compare-AuthWireSigningKeyAcl.ps1','ConnectorChannelTypes.ps1',
      'ConnectorChannelKey.ps1','New-AuthWireConnectorHealthProof.ps1','Invoke-AuthWireConnectorProbeJob.ps1')) {
  . (Join-Path $PSScriptRoot $file)
 }
 . (Join-Path $PSScriptRoot 'Test-AuthWireDeploymentCandidate.ps1') -LibraryOnly
 $key = [Security.Cryptography.CngKey]::Open($Config.KeyName,
     [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider,
     [Security.Cryptography.CngKeyOpenOptions]::MachineKey)
 try {
  $rsa = [Security.Cryptography.RSACng]::new($key)
  try {
   $keyPath = Join-Path (Join-Path $env:ProgramData 'Microsoft\Crypto\Keys') $key.UniqueName
   while (-not $StopEvent.WaitOne(0)) {
    try {
     Assert-AuthWireChannelPath $keyPath
     if (-not (Compare-AuthWireSigningKeyAcl $Config.ExpectedKeySddl (Get-Acl -LiteralPath $keyPath).Sddl).AclEquivalent) {
      throw 'CONNECTOR_KEY_ACL_MISMATCH'
     }
     Invoke-AuthWireConnectorDirectoryCycle $Config.BaseUrl $Binding $rsa
    } catch {
     if ($StopEvent.WaitOne(5000)) { break }
    }
   }
  } finally {
   $rsa.Dispose()
  }
 } finally {
  $key.Dispose()
 }
}
