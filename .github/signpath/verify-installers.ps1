param(
    [Parameter(Mandatory = $true)][string] $ArtifactPaths,
    [Parameter(Mandatory = $true)][string] $ExpectedThumbprint,
    [Parameter(Mandatory = $true)]
    [ValidateSet('x86_64-pc-windows-msvc', 'aarch64-pc-windows-msvc')]
    [string] $Target
)

$ErrorActionPreference = 'Stop'
$verify = Join-Path $PSScriptRoot 'verify-signature.ps1'
$paths = ConvertFrom-Json -InputObject $ArtifactPaths
$setup = @($paths | Where-Object { $_ -like '*.exe' })
$msi = @($paths | Where-Object { $_ -like '*.msi' })
if ($setup.Count -ne 1) { throw 'Expected one NSIS installer' }
if ($Target -eq 'x86_64-pc-windows-msvc' -and $msi.Count -ne 1) {
    throw 'Expected one x64 MSI installer'
}
foreach ($installer in ($setup + $msi)) {
    & $verify -Path $installer -ExpectedThumbprint $ExpectedThumbprint
}

# Tauri restores the unsigned build output after each bundle. Check the
# signed copies inside the installers that users actually receive.
$work = Join-Path $env:RUNNER_TEMP "verify-openjarvis-$([guid]::NewGuid())"
foreach ($package in $msi) {
    $image = Join-Path $work 'msi'
    New-Item -ItemType Directory -Path $image -Force | Out-Null
    $arguments = '/a "{0}" /qn /norestart TARGETDIR="{1}"' -f $package, $image
    $process = Start-Process -FilePath 'msiexec.exe' -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "MSI extraction failed with exit code $($process.ExitCode)" }
    $app = @(Get-ChildItem -LiteralPath $image -Recurse -File -Filter 'openjarvis-desktop.exe')
    if ($app.Count -ne 1) { throw 'Expected one desktop application in the MSI' }
    & $verify -Path $app[0].FullName -ExpectedThumbprint $ExpectedThumbprint
}

$installDirectory = Join-Path $work 'nsis'
$process = Start-Process -FilePath $setup[0] -ArgumentList "/S /D=$installDirectory" -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "NSIS installation failed with exit code $($process.ExitCode)" }
foreach ($binary in @('openjarvis-desktop.exe', 'uninstall.exe')) {
    & $verify -Path (Join-Path $installDirectory $binary) -ExpectedThumbprint $ExpectedThumbprint
}
