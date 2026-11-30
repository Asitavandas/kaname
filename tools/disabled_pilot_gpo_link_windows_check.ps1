#Requires -Version 5.1
param([string]$SdkRoot=(Join-Path $PSScriptRoot '..\windows\connector'))
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2
Add-Type -AssemblyName System.DirectoryServices.Protocols
. (Join-Path $SdkRoot 'PilotGpoLink.ps1')
$domain='DC=lab,DC=example'
$ou='OU=Pilot,'+$domain
$ouId=[guid]::NewGuid()
$gpo=[guid]::NewGuid()
$protected=[guid]::NewGuid()
$client=[guid]::NewGuid()
$sid='S-1-5-21-11-22-33-44'
$existing='[LDAP://cn={'+[guid]::NewGuid().ToString('D')+'},cn=policies,cn=system,'+$domain+';2]'
function Check($Ok,$Message) { if (-not $Ok) { throw $Message } }
function Reject($Action) {
    $rejected=$false
    try { & $Action | Out-Null } catch { $rejected=$true }
    Check $rejected 'Expected rejection'
}
$plan=New-AuthWirePilotLinkPlan $domain $ou $ouId $gpo $protected $existing $client $sid
Check ($plan.during.EndsWith($existing,[StringComparison]::Ordinal)) 'Existing link and its options must be preserved'
Check ($plan.during.StartsWith(('[LDAP://cn={'+$gpo.ToString('D')+'},cn=policies,cn=system,'+$domain+';1]'),[StringComparison]::Ordinal)) 'Only the new disabled link may be added'
Check (-not $plan.link_enabled -and -not $plan.link_enforced -and -not $plan.can_apply_gpo) 'Exercise cannot activate endpoints'
Check ((Get-AuthWirePilotLinkHash $plan) -ceq (Get-AuthWirePilotLinkHash (($plan|ConvertTo-Json -Depth 8 -Compress)|ConvertFrom-Json))) 'Receipt must match its exact input'
Reject { New-AuthWirePilotLinkPlan $domain $domain $ouId $gpo $protected $existing $client $sid }
Reject { New-AuthWirePilotLinkPlan $domain ('OU=Pilot,DC=other,DC=example') $ouId $gpo $protected $existing $client $sid }
Reject { New-AuthWirePilotLinkPlan $domain $ou $ouId $gpo $gpo $existing $client $sid }
Reject { New-AuthWirePilotLinkPlan $domain $ou $ouId $gpo $protected $plan.during $client $sid }
Reject { New-AuthWirePilotLinkPlan $domain $ou $ouId $gpo $protected 'invalid' $client $sid }
$conn=[pscustomobject]@{Requests=[Collections.Generic.List[object]]::new()}
$conn|Add-Member -MemberType ScriptMethod -Name SendRequest -Value {
    param($request)
    $this.Requests.Add($request)
    [pscustomobject]@{ResultCode=[DirectoryServices.Protocols.ResultCode]::Success}
}
Set-AuthWirePilotLinkExact $conn $ou $plan.before $plan.during
Set-AuthWirePilotLinkExact $conn $ou $plan.during $plan.before
$add=$conn.Requests[0]
$undo=$conn.Requests[1]
Check ($add.DistinguishedName -ceq $ou -and $add.Modifications.Count -eq 2 -and
       $add.Modifications[0].Name -ceq 'gPLink' -and $add.Modifications[0].Operation -eq 'Delete' -and
       $add.Modifications[0][0] -ceq $existing -and $add.Modifications[1].Operation -eq 'Add' -and
       $add.Modifications[1][0] -ceq $plan.during) 'Add must compare and replace exactly one attribute value'
Check ($undo.Modifications[0][0] -ceq $plan.during -and $undo.Modifications[1][0] -ceq $existing) 'Undo must require the exact owned value'
Set-AuthWirePilotLinkExact $conn $ou '' $plan.during
Set-AuthWirePilotLinkExact $conn $ou $plan.during ''
Check ($conn.Requests[2].Modifications.Count -eq 1 -and $conn.Requests[2].Modifications[0].Operation -eq 'Add') 'An empty baseline must use Add and honor a concurrent value'
Check ($conn.Requests[3].Modifications.Count -eq 1 -and $conn.Requests[3].Modifications[0].Operation -eq 'Delete') 'Undo to an empty baseline must delete only its exact value'
Reject { Set-AuthWirePilotLinkExact $conn $ou $existing $existing }
$tokens=$null
$errors=$null
$null=[Management.Automation.Language.Parser]::ParseFile((Join-Path $SdkRoot 'Invoke-AuthWireDisabledPilotLink.ps1'),[ref]$tokens,[ref]$errors)
Check ($errors.Count -eq 0) 'The Windows entry point must parse'
'Disabled pilot link checks passed'
