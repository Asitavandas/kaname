#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Review','Exercise','Restore')][string]$Mode='Review',
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-z0-9]+(?:[a-z0-9.-]*[a-z0-9])?$')][string]$Domain,
    [Parameter(Mandatory=$true)][guid]$OuId,
    [Parameter(Mandatory=$true)][guid]$GpoId,
    [Parameter(Mandatory=$true)][guid]$ProtectedGpoId,
    [Parameter(Mandatory=$true)][guid]$ComputerId,
    [Parameter(Mandatory=$true)][string]$ComputerSid,
    [Parameter(Mandatory=$true)][string]$GroupSid,
    [Parameter(Mandatory=$true)][string]$OwnershipMarker,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Publisher,
    [ValidatePattern('^[0-9a-f]{64}$')][string]$ReviewSha256,
    [string]$Acknowledge
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2
Import-Module ActiveDirectory
Import-Module GroupPolicy
Add-Type -AssemblyName System.DirectoryServices.Protocols
foreach($file in @($PSCommandPath,(Join-Path $PSScriptRoot 'PilotGpoLink.ps1'))) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ine $Publisher) { throw 'PILOT_LINK_SIGNATURE_REJECTED' }
}
. (Join-Path $PSScriptRoot 'PilotGpoLink.ps1')
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
try {
    if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'PILOT_LINK_LOCAL_ADMIN_REQUIRED' }
}
finally { $identity.Dispose() }
$domainView = Get-ADDomain -Identity $Domain -Server $Domain
$pdc = [string]$domainView.PDCEmulator
$rootDn = [string]$domainView.DistinguishedName
$hostName = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
$localFqdn = $hostName.HostName+'.'+$hostName.DomainName
if ($domainView.DNSRoot -ine $Domain -or $pdc -ine $localFqdn -or
    $ComputerSid -notlike ($domainView.DomainSID.Value+'-*') -or $GroupSid -notlike ($domainView.DomainSID.Value+'-*') -or
    $GpoId -eq $ProtectedGpoId) { throw 'PILOT_LINK_PDC_REQUIRED' }

function Read-PilotOu {
    $ou = Get-ADOrganizationalUnit -Identity $OuId -Server $pdc -Properties gPLink,allowedAttributesEffective
    if ($ou.ObjectGUID -ne $OuId -or $ou.DistinguishedName -notmatch ('\AOU=[a-z0-9 _-]+,'+[regex]::Escape($rootDn)+'\z') -or
        @($ou.allowedAttributesEffective | ForEach-Object { [string]$_ }) -inotcontains 'gPLink') { throw 'PILOT_LINK_OU_REJECTED' }
    return $ou
}
function Read-PilotPlan {
    $ou = Read-PilotOu
    $computers = @(Get-ADComputer -Filter * -SearchBase $ou.DistinguishedName -SearchScope Subtree -Server $pdc -ResultSetSize 2)
    if ($computers.Count -ne 1 -or $computers[0].ObjectGUID -ne $ComputerId -or $computers[0].SID.Value -cne $ComputerSid -or
        -not $computers[0].Enabled -or ($computers[0].DistinguishedName -ine ('CN='+$computers[0].Name+','+$ou.DistinguishedName))) {
        throw 'PILOT_LINK_COMPUTER_SCOPE_CHANGED'
    }
    $group = Get-ADGroup -Identity $GroupSid -Server $pdc
    $members = @(Get-ADGroupMember -Identity $group -Server $pdc)
    if ($group.SID.Value -cne $GroupSid -or $group.GroupCategory -ne 'Security' -or
        @($members | Where-Object { $_.SID.Value -ceq $ComputerSid -and $_.ObjectClass -ceq 'computer' }).Count -ne 1) {
        throw 'PILOT_LINK_SECURITY_FILTER_REJECTED'
    }
    $gpo = Get-GPO -Guid $GpoId -Domain $Domain -Server $pdc
    $acl = @(Get-GPPermission -Guid $GpoId -All -Domain $Domain -Server $pdc)
    $apply = @($acl | Where-Object { $_.Permission -eq 'GpoApply' })
    if ($gpo.Id -ne $GpoId -or $gpo.Description -cne $OwnershipMarker -or
        -not $OwnershipMarker.StartsWith('AuthWireDeployment:v1;',[StringComparison]::Ordinal) -or
        -not $OwnershipMarker.EndsWith(';scope='+$GroupSid,[StringComparison]::Ordinal) -or $gpo.WmiFilter -or
        $apply.Count -ne 1 -or $apply[0].Trustee.Sid.Value -cne $GroupSid -or
        @($acl | Where-Object { $_.Permission -eq 'GpoCustom' }).Count) { throw 'PILOT_LINK_GPO_SCOPE_REJECTED' }
    $report = Get-GPOReport -Guid $GpoId -Domain $Domain -Server $pdc -ReportType Xml
    if ($report.Length -gt 1048576 -or $report.IndexOf('<!DOCTYPE',[StringComparison]::OrdinalIgnoreCase) -ge 0) { throw 'PILOT_LINK_REPORT_REJECTED' }
    $xml = [xml]::new(); $xml.XmlResolver = $null; $xml.LoadXml($report)
    $versions = @($xml.SelectNodes("/*[local-name()='GPO']/*[local-name()='Computer' or local-name()='User']/*[local-name()='VersionDirectory' or local-name()='VersionSysvol']"))
    if ($versions.Count -ne 4 -or @($versions|Where-Object InnerText -cne '0').Count -or
        $xml.SelectNodes("/*[local-name()='GPO']/*[local-name()='LinksTo']").Count -or
        $xml.SelectNodes("/*[local-name()='GPO']/*[local-name()='Computer' or local-name()='User']/*[local-name()='ExtensionData']").Count) {
        throw 'PILOT_LINK_REQUIRES_EMPTY_UNLINKED_GPO'
    }
    New-AuthWirePilotLinkPlan $rootDn $ou.DistinguishedName $OuId $GpoId $ProtectedGpoId ([string]$ou.gPLink) $ComputerId $ComputerSid
}
function Write-PilotReceipt([string]$Name,$Value) {
    $file = [IO.File]::Open((Join-Path $PSScriptRoot $Name),[IO.FileMode]::CreateNew)
    try {
        $bytes = [Text.UTF8Encoding]::new($false,$true).GetBytes(($Value|ConvertTo-Json -Depth 8 -Compress))
        $file.Write($bytes,0,$bytes.Length)
        $file.Flush($true)
    }
    finally { $file.Dispose() }
}
function Open-PilotLdap {
    $value = [DirectoryServices.Protocols.LdapConnection]::new($pdc)
    try {
        $value.AuthType = [DirectoryServices.Protocols.AuthType]::Kerberos
        $value.Timeout = [TimeSpan]::FromSeconds(10)
        $value.SessionOptions.ProtocolVersion = 3
        $value.SessionOptions.Signing = $true
        $value.SessionOptions.Sealing = $true
        $value.SessionOptions.ReferralChasing = [DirectoryServices.Protocols.ReferralChasingOptions]::None
        $value.Bind()
        return $value
    }
    catch { $value.Dispose(); throw }
}
function Restore-PilotLink($Plan,$Connection) {
    $current = Read-PilotOu
    if ($current.DistinguishedName -cne $Plan.ou_dn) { throw 'PILOT_LINK_TARGET_MOVED' }
    $value = [string]$current.gPLink
    if ($value -ceq $Plan.before) { return }
    if ($value -cne $Plan.during) { throw 'PILOT_LINK_CHANGED_STOP_FOR_REVIEW' }
    Set-AuthWirePilotLinkExact $Connection $Plan.ou_dn $Plan.during $Plan.before
    if ([string](Read-PilotOu).gPLink -cne $Plan.before) { throw 'PILOT_LINK_RESTORE_UNVERIFIED' }
}

if ($Mode -ceq 'Restore') {
    if ($Acknowledge -cne 'restore_only_the_owned_disabled_link') { throw 'PILOT_LINK_RESTORE_ACK_REQUIRED' }
    $plan = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'exercise-intent.json') -Raw | ConvertFrom-Json
    $expected = New-AuthWirePilotLinkPlan $rootDn $plan.ou_dn $OuId $GpoId $ProtectedGpoId $plan.before $ComputerId $ComputerSid
    if ((Get-AuthWirePilotLinkHash $expected) -cne $ReviewSha256 -or (Get-AuthWirePilotLinkHash $plan) -cne $ReviewSha256) { throw 'PILOT_LINK_RECEIPT_REJECTED' }
    $ldap = Open-PilotLdap
    try { Restore-PilotLink $plan $ldap }
    finally { $ldap.Dispose() }
    Write-PilotReceipt 'restore-result.json' ([ordered]@{restored=$true; review_sha256=$ReviewSha256})
    return
}
$plan = Read-PilotPlan
$observedHash = Get-AuthWirePilotLinkHash $plan
if ($observedHash -cne (Get-AuthWirePilotLinkHash (Read-PilotPlan))) { throw 'PILOT_LINK_OBSERVATIONS_CHANGED' }
if ($Mode -ceq 'Review') {
    [ordered]@{plan=$plan;review_sha256=$observedHash}|ConvertTo-Json -Depth 8 -Compress
    return
}
if ($Acknowledge -cne 'exercise_and_restore_disabled_pilot_link' -or $observedHash -cne $ReviewSha256) {
    throw 'PILOT_LINK_REVIEW_REQUIRED'
}
Write-PilotReceipt 'exercise-intent.json' $plan
$connection = Open-PilotLdap
try {
    Set-AuthWirePilotLinkExact $connection $plan.ou_dn $plan.before $plan.during
    if ([string](Read-PilotOu).gPLink -cne $plan.during) { throw 'PILOT_LINK_DURING_STATE_CHANGED' }
    $direct = @((Get-GPInheritance -Target $plan.ou_dn -Domain $Domain -Server $pdc).GpoLinks |
        Where-Object { $_.GpoId -eq $GpoId })
    if ($direct.Count -ne 1 -or $direct[0].Enabled -or $direct[0].Enforced) { throw 'PILOT_LINK_DISABLED_READBACK_FAILED' }
    Write-PilotReceipt 'disabled-observed.json' ([ordered]@{review_sha256=$ReviewSha256;enabled=$false;enforced=$false})
}
finally {
    try { Restore-PilotLink $plan $connection }
    finally { $connection.Dispose() }
}
$post = Read-PilotPlan
if ((Get-AuthWirePilotLinkHash $post) -cne $ReviewSha256) { throw 'PILOT_LINK_RESTORE_SCOPE_CHANGED' }
$result = [ordered]@{status='disabled_pilot_link_exercise_passed';review_sha256=$ReviewSha256;baseline_restored=$true;can_apply_gpo=$false}
Write-PilotReceipt 'exercise-result.json' $result
$result|ConvertTo-Json -Compress
