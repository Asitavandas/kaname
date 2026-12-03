"""Sources admitted by immutable dev45 operator deliveries, before CRL refresh.

Historical archive/file pins stay exact when the current product advances.
Current service source pin validation is independent of these fixtures.
"""
FROZEN = {
    'ConnectorServiceRuntime.ps1': 'connector-runtime-dev45.ps1',
    'ConnectorChannelTypes.ps1': 'connector-channel-types-dev45.ps1',
    'CombinedStagingPreview.ps1': 'combined-staging-preview-dev45.ps1',
    'ConnectorServiceUpgrade.ps1': 'connector-upgrade-dev45.ps1',
    'ConnectorServiceHost.cs': 'connector-host-dev45.cs',
    'Install-AuthWireConnectorService.ps1': 'connector-installer-dev45.ps1',
    'CombinedCandidateContent.ps1': 'combined-public-content-dev45.ps1',
    'Invoke-AuthWireCombinedJob.ps1': 'combined-job-dev45.ps1',
    'ConnectorServicePackage.ps1': 'connector-package-dev45.ps1',
    'New-AuthWireConnectorServicePackage.ps1': 'connector-builder-dev45.ps1',
    'Update-AuthWireConnectorService.ps1': 'connector-updater-dev45.ps1',
}


def connector_source(root, name):
    if name in FROZEN:
        return root/'tests/fixtures'/FROZEN[name]
    return root/'windows/connector'/name
