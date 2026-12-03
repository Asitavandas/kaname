$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'This proof requires a disposable GitHub-hosted Windows runner.'
}
$Root = Join-Path $env:RUNNER_TEMP ('AuthWire-B035-Signing-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $Root
$result = [ordered]@{Passed=$false; Stage='generate'; Tests=@{}}
$signers = @()
$trust = [Security.Cryptography.X509Certificates.X509Store]::new('Root','LocalMachine')
$publishers = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPublisher','LocalMachine')
$public = @()

function Run-Payload([string]$ScriptFile,[string]$Label,[string]$Pin) {
    $receipt = Join-Path $Root 'receipt.txt'
    if (Test-Path -LiteralPath $receipt) { Remove-Item -LiteralPath $receipt }
    $check = Get-AuthenticodeSignature -LiteralPath $ScriptFile
    $matchesPin = $check.Status -eq 'Valid' -and $check.SignerCertificate.Thumbprint -ceq $Pin
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $savedPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $processOutput = @(& $exe -NoProfile -NonInteractive -ExecutionPolicy AllSigned -File $ScriptFile 2>&1)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $savedPreference
    }
    $ran = $exitCode -eq 0 -and (Test-Path -LiteralPath $receipt)
    if ($ran) { $ran = (Get-Content -LiteralPath $receipt -Raw).Trim() -ceq $Label }
    $message = (($processOutput | ForEach-Object {[string]$_}) -join ' ').Trim()
    if ($message.Length -gt 240) { $message = $message.Substring(0,240) }
    return @{Runs=$ran; PinValid=$matchesPin; Authenticode=$check.Status.ToString(); ExitCode=$exitCode; Detail=$message}
}

try {
    $trust.Open('ReadWrite')
    $publishers.Open('ReadWrite')
    foreach ($label in @('first','renewed')) {
        $certOptions=@{
            Type='CodeSigningCert'
            Subject=('CN=AuthWire B03.5 disposable '+$label)
            CertStoreLocation='Cert:\CurrentUser\My'
            KeyAlgorithm='RSA'
            KeyLength=3072
            Provider='Microsoft Software Key Storage Provider'
            KeyExportPolicy='NonExportable'
            HashAlgorithm='SHA256'
            NotAfter=(Get-Date).AddHours(2)
        }
        $signers += New-SelfSignedCertificate @certOptions
    }
    $old,$new = $signers
    $public = @($signers | ForEach-Object {[Security.Cryptography.X509Certificates.X509Certificate2]::new($_.RawData)})
    $trust.Add($public[0])
    $publishers.Add($public[0])
    Write-Host 'Original publisher trust installed on the disposable runner.'
    $oldScript = Join-Path $Root 'old.ps1'
    $newScript = Join-Path $Root 'renewed.ps1'
    [IO.File]::WriteAllText($oldScript, '[IO.File]::WriteAllText((Join-Path $PSScriptRoot ''receipt.txt''),''old'')', [Text.Encoding]::Unicode)
    [IO.File]::WriteAllText($newScript, '[IO.File]::WriteAllText((Join-Path $PSScriptRoot ''receipt.txt''),''renewed'')', [Text.Encoding]::Unicode)
    $result.Stage = 'sign'
    $null = Set-AuthenticodeSignature -FilePath $oldScript -Certificate $old -HashAlgorithm SHA256
    $null = Set-AuthenticodeSignature -FilePath $newScript -Certificate $new -HashAlgorithm SHA256
    $result.Stage = 'before_overlap'
    $result.Tests.Original = Run-Payload $oldScript old $old.Thumbprint
    $result.Tests.NewUntrusted = Run-Payload $newScript renewed $new.Thumbprint
    $result.Stage = 'overlap'
    $trust.Add($public[1])
    $publishers.Add($public[1])
    Write-Host 'Renewed publisher trust installed on the disposable runner.'
    $result.Tests.OldDuringOverlap = Run-Payload $oldScript old $old.Thumbprint
    $result.Tests.NewDuringOverlap = Run-Payload $newScript renewed $new.Thumbprint
    $result.Tests.NewWithOldPin = Run-Payload $newScript renewed $old.Thumbprint
    $result.Stage = 'retire_previous'
    $publishers.Remove($public[0])
    $trust.Remove($public[0])
    $result.Tests.OldAfterRetirement = Run-Payload $oldScript old $old.Thumbprint
    $result.Tests.NewAfterRetirement = Run-Payload $newScript renewed $new.Thumbprint
    $result.Passed = $result.Tests.Original.Runs -and $result.Tests.Original.PinValid -and
        !$result.Tests.NewUntrusted.Runs -and !$result.Tests.NewUntrusted.PinValid -and
        $result.Tests.OldDuringOverlap.Runs -and $result.Tests.OldDuringOverlap.PinValid -and
        $result.Tests.NewDuringOverlap.Runs -and $result.Tests.NewDuringOverlap.PinValid -and
        !$result.Tests.NewWithOldPin.PinValid -and !$result.Tests.OldAfterRetirement.Runs -and
        $result.Tests.NewAfterRetirement.Runs -and $result.Tests.NewAfterRetirement.PinValid
    $result.Stage = 'measured'
} catch {
    $result.ErrorType = $_.Exception.GetType().Name
    $result.ErrorLine = $_.InvocationInfo.ScriptLineNumber
} finally {
    foreach ($certificate in $public) {
        $trust.Remove($certificate)
        $publishers.Remove($certificate)
        $certificate.Dispose()
    }
    foreach ($certificate in $signers) {
        Remove-Item -LiteralPath ('Cert:\CurrentUser\My\'+$certificate.Thumbprint) -DeleteKey -ErrorAction SilentlyContinue
        $certificate.Dispose()
    }
    $trust.Close()
    $publishers.Close()
    $result | ConvertTo-Json -Depth 6 -Compress
}
Remove-Item -LiteralPath $Root -Recurse -Force
if (!$result.Passed) { throw 'Authenticode rollover proof did not pass.' }
