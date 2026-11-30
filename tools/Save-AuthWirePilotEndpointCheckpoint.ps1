#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Capture','Verify')][string]$Mode='Capture',
    [Parameter(Mandatory=$true)][string]$ComputerName,
    [Parameter(Mandatory=$true)][guid]$StageId,
    [Parameter(Mandatory=$true)][string]$PackageSha256,
    [string]$ExpectedReceiptSha256
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2

$utf8=[Text.UTF8Encoding]::new($false,$true)
$programData=[Environment]::GetFolderPath('CommonApplicationData')
$client=Join-Path $programData 'AuthWire'
$checkpoint=Join-Path $programData ('AuthWire-EndpointCheckpoint-'+$StageId.ToString('N'))
$fileNames=@('AuthWire-Client.ps1','Install-AuthWire.ps1','config.json','root-ca.pem','issuer-ca.pem','https-trust.pem')
$taskNames=@('AuthWire Certificate Enrollment','AuthWire Certificate Enrollment Retry','AuthWire CRL Refresh')
$systemIds=@('SYSTEM','NT AUTHORITY\SYSTEM','S-1-5-18')
if($StageId -eq [guid]::Empty -or $env:COMPUTERNAME -ine $ComputerName -or $PackageSha256 -cnotmatch '\A[0-9a-f]{64}\z' -or
   (Get-NetAdapter -Name 'Ethernet1').Status -ne 'Up'){throw 'ENDPOINT_CHECKPOINT_SCOPE_REJECTED'}
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
try{
    if(-not [Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){
        throw 'ENDPOINT_CHECKPOINT_ADMIN_REQUIRED'
    }
}finally{$identity.Dispose()}

function Get-Hash([byte[]]$Bytes){
    $sha=[Security.Cryptography.SHA256]::Create()
    try{return ([BitConverter]::ToString($sha.ComputeHash($Bytes))).Replace('-','').ToLowerInvariant()}
    finally{$sha.Dispose()}
}
function Assert-LocalPath([string]$Path){
    $current=$Path
    while($current){
        if([IO.File]::GetAttributes($current) -band [IO.FileAttributes]::ReparsePoint){throw 'ENDPOINT_CHECKPOINT_REPARSE_REJECTED'}
        $current=[IO.Path]::GetDirectoryName($current)
    }
}
function Read-Bytes([string]$Path){
    Assert-LocalPath $Path
    $file=[IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    try{
        if($file.Length -lt 1 -or $file.Length -gt 1048576){throw 'ENDPOINT_CHECKPOINT_FILE_LIMIT'}
        $buffer=[IO.MemoryStream]::new()
        try{$file.CopyTo($buffer);return ,$buffer.ToArray()}finally{$buffer.Dispose()}
    }finally{$file.Dispose()}
}
function Write-NewBytes([string]$Path,[byte[]]$Bytes){
    $file=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try{$file.Write($Bytes,0,$Bytes.Length);$file.Flush($true)}finally{$file.Dispose()}
}
function Assert-Private([string]$Path){
    Assert-LocalPath $Path
    $acl=Get-Acl -LiteralPath $Path
    $sid=[Security.Principal.SecurityIdentifier]
    $allowed=@('S-1-5-18','S-1-5-32-544')
    if(-not $acl.AreAccessRulesProtected -or $acl.GetOwner($sid).Value -cnotin $allowed -or
       @($acl.GetAccessRules($true,$true,$sid)|Where-Object {$_.AccessControlType -ne 'Allow' -or $_.IdentityReference.Value -cnotin $allowed}).Count){
        throw 'ENDPOINT_CHECKPOINT_ACL_REJECTED'
    }
    return $acl.Sddl
}

$scheduler=New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$folder=$scheduler.GetFolder('\')
function Read-Endpoint([string]$CopyTo){
    $rootAcl=Assert-Private $client
    foreach($name in @('pending.json','retry.json')){
        if(Test-Path -LiteralPath (Join-Path $client $name)){throw 'ENDPOINT_CHECKPOINT_ENROLLMENT_PENDING'}
    }
    $files=@(foreach($name in $fileNames){
        $path=Join-Path $client $name
        $acl=Assert-Private $path
        $bytes=Read-Bytes $path
        if($CopyTo){Write-NewBytes (Join-Path $CopyTo $name) $bytes}
        [pscustomobject][ordered]@{name=$name;sha256=(Get-Hash $bytes);sddl=$acl}
    })
    $tasks=@(for($i=0;$i -lt $taskNames.Count;$i++){
        $task=Get-ScheduledTask -TaskPath '\' -TaskName $taskNames[$i] -ErrorAction SilentlyContinue
        if(-not $task){
            if($i -ne 1){throw 'ENDPOINT_CHECKPOINT_TASK_REQUIRED'}
            [pscustomobject][ordered]@{name=$taskNames[$i];present=$false}
            continue
        }
        if($task.State -ne 'Ready' -or $task.Principal.UserId -notin $systemIds -or
           $task.Principal.LogonType.ToString() -ne 'ServiceAccount'){throw 'ENDPOINT_CHECKPOINT_TASK_STATE_REJECTED'}
        $registered=$folder.GetTask($taskNames[$i]);$xml=$utf8.GetBytes([string]$registered.Xml)
        if($xml.Length -lt 1 -or $xml.Length -gt 65536){throw 'ENDPOINT_CHECKPOINT_TASK_LIMIT'}
        if($CopyTo){Write-NewBytes (Join-Path $CopyTo ('task-'+$i+'.xml')) $xml}
        [pscustomobject][ordered]@{name=$taskNames[$i];present=$true;sha256=(Get-Hash $xml);sddl=[string]$registered.GetSecurityDescriptor(7)}
    })
    $installed=Read-Bytes (Join-Path $client 'installed.json')
    $state=$utf8.GetString($installed)|ConvertFrom-Json
    if($state.thumbprint -notmatch '\A[a-fA-F0-9]{40}\z'){throw 'ENDPOINT_CHECKPOINT_IDENTITY_REJECTED'}
    $certificate=Get-Item -LiteralPath ('Cert:\LocalMachine\My\'+$state.thumbprint)
    if(-not $certificate.HasPrivateKey -or $certificate.NotBefore -gt (Get-Date) -or $certificate.NotAfter -le (Get-Date)){
        throw 'ENDPOINT_CHECKPOINT_CERTIFICATE_NOT_READY'
    }
    $trust=@(foreach($pair in @(@('root-ca.pem','Root'),@('issuer-ca.pem','CA'),@('https-trust.pem','Root'))){
        $ca=[Security.Cryptography.X509Certificates.X509Certificate2]::new((Join-Path $client $pair[0]))
        try{[pscustomobject][ordered]@{asset=$pair[0];store=$pair[1];thumbprint=$ca.Thumbprint;
            present=(Test-Path -LiteralPath ('Cert:\LocalMachine\'+$pair[1]+'\'+$ca.Thumbprint))}}
        finally{$ca.Dispose()}
    })
    return [pscustomobject][ordered]@{root_sddl=$rootAcl;files=$files;tasks=$tasks;trust=$trust;
        installed_record_sha256=(Get-Hash $installed);certificate_sha256=(Get-Hash $certificate.RawData)}
}

function Confirm-Checkpoint([string]$Path,[string]$ReceiptSha256){
    $null=Assert-Private $Path
    $bytes=Read-Bytes (Join-Path $Path 'receipt.json')
    if((Get-Hash $bytes) -cne $ReceiptSha256){throw 'ENDPOINT_CHECKPOINT_RECEIPT_CHANGED'}
    $receipt=$utf8.GetString($bytes)|ConvertFrom-Json
    if($receipt.format -cne 'AuthWirePilotEndpointCheckpointV1' -or $receipt.computer -ine $ComputerName -or
       $receipt.stage_id -cne $StageId.ToString('D') -or $receipt.package_sha256 -cne $PackageSha256){throw 'ENDPOINT_CHECKPOINT_RECEIPT_SCOPE'}
    for($i=0;$i -lt $fileNames.Count;$i++){
        $row=$receipt.endpoint.files[$i]
        if($row.name -cne $fileNames[$i] -or (Get-Hash (Read-Bytes (Join-Path $Path $row.name))) -cne $row.sha256){
            throw 'ENDPOINT_CHECKPOINT_FILE_CHANGED'
        }
        $null=[Security.AccessControl.RawSecurityDescriptor]::new($row.sddl)
    }
    for($i=0;$i -lt $taskNames.Count;$i++){
        $row=$receipt.endpoint.tasks[$i]
        if($row.name -cne $taskNames[$i]){throw 'ENDPOINT_CHECKPOINT_TASK_SET_CHANGED'}
        if(-not $row.present){continue}
        $xml=Read-Bytes (Join-Path $Path ('task-'+$i+'.xml'))
        if((Get-Hash $xml) -cne $row.sha256){throw 'ENDPOINT_CHECKPOINT_TASK_CHANGED'}
        $definition=$scheduler.NewTask(0)
        $definition.XmlText=$utf8.GetString($xml)
        if($definition.Principal.UserId -notin $systemIds -or $definition.Principal.LogonType -ne 5){throw 'ENDPOINT_CHECKPOINT_TASK_XML_REJECTED'}
        $null=[Security.AccessControl.RawSecurityDescriptor]::new($row.sddl)
    }
    return $receipt
}

if($Mode -ceq 'Verify'){
    if($ExpectedReceiptSha256 -cnotmatch '\A[0-9a-f]{64}\z'){throw 'ENDPOINT_CHECKPOINT_RECEIPT_REQUIRED'}
    $receipt=Confirm-Checkpoint $checkpoint $ExpectedReceiptSha256
    $digest=$ExpectedReceiptSha256
}else{
    if(Test-Path -LiteralPath $checkpoint){throw 'ENDPOINT_CHECKPOINT_ALREADY_EXISTS'}
    Assert-LocalPath $programData
    $temporary=$checkpoint+'.'+[guid]::NewGuid().ToString('N')
    $security=[Security.AccessControl.DirectorySecurity]::new()
    $security.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
    $null=[IO.Directory]::CreateDirectory($temporary,$security)
    try{
        $endpoint=Read-Endpoint $temporary
        $second=Read-Endpoint ''
        if(($endpoint|ConvertTo-Json -Depth 8 -Compress) -cne ($second|ConvertTo-Json -Depth 8 -Compress)){
            throw 'ENDPOINT_CHECKPOINT_SOURCE_CHANGED'
        }
        $receipt=[pscustomobject][ordered]@{format='AuthWirePilotEndpointCheckpointV1';computer=$env:COMPUTERNAME;
            stage_id=$StageId.ToString('D');package_sha256=$PackageSha256;captured_at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds();endpoint=$endpoint}
        $bytes=$utf8.GetBytes(($receipt|ConvertTo-Json -Depth 9 -Compress));$digest=Get-Hash $bytes
        Write-NewBytes (Join-Path $temporary 'receipt.json') $bytes
        $null=Confirm-Checkpoint $temporary $digest
        [IO.Directory]::Move($temporary,$checkpoint)
    }finally{if([IO.Directory]::Exists($temporary)){[IO.Directory]::Delete($temporary,$true)}}
}
[pscustomobject]@{event='AuthWirePilotEndpointCheckpointVerified';mode=$Mode;computer=$receipt.computer;
    stage_id=$receipt.stage_id;receipt_sha256=$digest;files=$receipt.endpoint.files.Count;
    registered_tasks=@($receipt.endpoint.tasks|Where-Object present).Count;ethernet1=[string](Get-NetAdapter -Name Ethernet1).Status;
    endpoint_policy_applied=$false;private_key_exported=$false}|ConvertTo-Json -Compress
