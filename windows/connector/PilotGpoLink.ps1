# Local pilot link preparation. Only a disabled, non-enforced link is produced.
Set-StrictMode -Version 2

function Get-AuthWirePilotLinkHash($Value) {
    $bytes = [Text.UTF8Encoding]::new($false,$true).GetBytes(($Value | ConvertTo-Json -Depth 8 -Compress))
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function New-AuthWirePilotLinkPlan {
    param([string]$DomainDn,[string]$OuDn,[guid]$OuId,[guid]$GpoId,[guid]$ProtectedGpoId,
          [string]$ExistingLinks,[guid]$ComputerId,[string]$ComputerSid)
    if ($DomainDn -notmatch '\ADC=[a-z0-9-]+(?:,DC=[a-z0-9-]+)+\z' -or
        $OuDn -notmatch ('\AOU=[a-z0-9 _-]+,'+[regex]::Escape($DomainDn)+'\z') -or
        [guid]::Empty -in @($OuId,$GpoId,$ComputerId,$ProtectedGpoId) -or $GpoId -eq $ProtectedGpoId -or
        $ComputerSid -cnotmatch '\AS-1-5-21-(?:[1-9][0-9]{0,9}-){3}[1-9][0-9]{0,9}\z') {
        throw 'PILOT_LINK_SCOPE_REJECTED'
    }
    if ($ExistingLinks.Length -gt 32768) { throw 'PILOT_LINK_BASELINE_REJECTED' }
    $base = '[LDAP://cn={'+$GpoId.ToString('D')+'},cn=policies,cn=system,'+$DomainDn
    $shape = '\A(?:\[LDAP://cn=\{[a-f0-9-]{36}\},cn=policies,cn=system,'+[regex]::Escape($DomainDn)+';[0-3]\])+\z'
    if ($ExistingLinks.Length -and ($ExistingLinks -notmatch $shape -or
        $ExistingLinks.IndexOf($base,[StringComparison]::OrdinalIgnoreCase) -ge 0)) {
        throw 'PILOT_LINK_BASELINE_REJECTED'
    }
    [pscustomobject][ordered]@{
        format='AuthWireDisabledPilotLinkV1'
        ou_id=$OuId.ToString('D'); ou_dn=$OuDn
        gpo_id=$GpoId.ToString('D'); protected_gpo_id=$ProtectedGpoId.ToString('D')
        computer_id=$ComputerId.ToString('D'); computer_sid=$ComputerSid
        before=$ExistingLinks; during=($base+';1]'+$ExistingLinks)
        link_enabled=$false; link_enforced=$false; can_apply_gpo=$false
    }
}

function Set-AuthWirePilotLinkExact {
    param($Connection,[string]$OuDn,[AllowEmptyString()][string]$Before,[AllowEmptyString()][string]$After)
    if ($Before -ceq $After -or (-not $Before -and -not $After)) { throw 'PILOT_LINK_NO_CHANGE' }
    # gPLink is single-valued. A mismatched old value cannot be deleted, and an
    # Add on an unexpected existing value fails. AD applies this as one modify.
    $request = [DirectoryServices.Protocols.ModifyRequest]::new()
    $request.DistinguishedName = $OuDn
    foreach ($step in @(@{operation='Delete';value=$Before},@{operation='Add';value=$After})) {
        if (-not $step.value) { continue }
        $item = [DirectoryServices.Protocols.DirectoryAttributeModification]::new()
        $item.Name = 'gPLink'
        $item.Operation = [DirectoryServices.Protocols.DirectoryAttributeOperation]$step.operation
        $null = $item.Add([string]$step.value)
        $null = $request.Modifications.Add($item)
    }
    $reply = $Connection.SendRequest($request)
    if ($reply.ResultCode -ne [DirectoryServices.Protocols.ResultCode]::Success) { throw 'PILOT_LINK_LDAP_MODIFY_FAILED' }
}
