<#
.SYNOPSIS
  Fresh-install, update and uninstall a Windows desktop bundle (NSIS or MSI)
  and verify the bundled Ollama runtime at each step.

.DESCRIPTION
  The update step mimics tauri-plugin-updater's installer arguments while the
  previously installed ollama.exe and a lib\ollama runner are running, as an
  installed app would leave them. The update installer must stop them, finish
  without requiring a reboot, and leave every runtime file identical to the
  expected stage. Build V2 from a stage whose Ollama binaries differ from V1
  so that the replacement of locked files is observable. Use a new install
  folder and a new sibling folder for the similarly named stand-in processes.

  The install folder should contain a space, an apostrophe and brackets (the
  default does). An Ollama stand-in also runs from a "wildcard twin" folder,
  the same path without brackets, which a bracket-as-pattern match would
  wrongly select; the installers must leave it running.

.EXAMPLE
  ./verify-windows-install.ps1 -Format nsis -V1 v1-setup.exe -V2 v2-setup.exe `
    -Stage binaries/ollama-runtime-x86_64-pc-windows-msvc `
    -Sidecar binaries/ollama-x86_64-pc-windows-msvc.exe -V2Version 1.0.2 `
    -InstallDir "$env:RUNNER_TEMP\Open Jarvis [nsis] O'Brien"
#>
param(
  [Parameter(Mandatory)] [ValidateSet('nsis', 'msi')] [string] $Format,
  [Parameter(Mandatory)] [string] $V1,
  [Parameter(Mandatory)] [string] $V2,
  # Expected V2 runtime directory and sidecar, as staged by download-ollama.sh.
  [Parameter(Mandatory)] [string] $Stage,
  [Parameter(Mandatory)] [string] $Sidecar,
  [Parameter(Mandatory)] [string] $V2Version,
  [string] $InstallDir = (Join-Path ([IO.Path]::GetTempPath()) "Open Jarvis [$Format] O'Brien"),
  [string] $LogDir = (Join-Path ([IO.Path]::GetTempPath()) "openjarvis-install-$Format"),
  [int] $TimeoutSeconds = 900
)

$ErrorActionPreference = 'Stop'
# Every path below is used literally: -LiteralPath for files, and processes are
# started through ProcessStartInfo because Start-Process resolves wildcards.
$V1 = (Get-Item -LiteralPath $V1).FullName
$V2 = (Get-Item -LiteralPath $V2).FullName
$Stage = (Get-Item -LiteralPath $Stage).FullName
$Sidecar = (Get-Item -LiteralPath $Sidecar).FullName
$InstallDir = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$twinDir = Join-Path (Split-Path -Parent $InstallDir) ((Split-Path -Leaf $InstallDir) -replace '[\[\]]', '')
if ($twinDir -eq $InstallDir) { $twinDir += ' twin' }
if (Test-Path -LiteralPath $InstallDir) { throw "Smoke-test install directory already exists: $InstallDir" }
if (Test-Path -LiteralPath $twinDir) { throw "Smoke-test twin directory already exists: $twinDir" }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Step($message) { Write-Host "==> [$Format] $message" }

function Start-Literal($file, [string] $arguments, [switch] $Capture, [switch] $Quiet) {
  $info = New-Object Diagnostics.ProcessStartInfo $file, $arguments
  $info.UseShellExecute = $false
  $info.CreateNoWindow = $true
  $info.RedirectStandardOutput = $Capture -or $Quiet
  $info.RedirectStandardError = $Capture -or $Quiet
  $process = [Diagnostics.Process]::Start($info)
  if ($Quiet) {
    # Drain and discard, so a chatty process never blocks on a full pipe.
    $process.BeginOutputReadLine()
    $process.BeginErrorReadLine()
  }
  $process
}

function Invoke-Installer($file, [string] $arguments, $name) {
  Step "$name`: $file $arguments"
  $process = Start-Literal $file $arguments
  if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
    $process.Kill()
    throw "$name timed out after $TimeoutSeconds s (likely blocked on a file in use)"
  }
  if ($process.ExitCode -ne 0) {
    throw "$name exited with $($process.ExitCode) (3010 means files were in use and a reboot is required)"
  }
}

function Install-Fresh($installer) {
  if ($Format -eq 'nsis') {
    # /D must be last and unquoted; it takes the rest of the command line.
    Invoke-Installer $installer "/S /D=$InstallDir" 'Fresh install'
  } else {
    Invoke-Installer 'msiexec.exe' ("/i `"$installer`" /qn /norestart INSTALLDIR=`"$InstallDir\`" " +
      "/l*v `"$LogDir\install.log`"") 'Fresh install'
  }
}

function Update-WithUpdaterArgs($installer) {
  # Same arguments tauri-plugin-updater uses in its default passive mode, except
  # MSI's /promptrestart, which would block CI; /norestart surfaces 3010 instead.
  if ($Format -eq 'nsis') {
    Invoke-Installer $installer '/P /UPDATE' 'Update'
  } else {
    Invoke-Installer 'msiexec.exe' "/i `"$installer`" /passive /norestart /l*v `"$LogDir\update.log`"" 'Update'
  }
}

function Uninstall($installer) {
  if ($Format -eq 'nsis') {
    Invoke-Installer (Join-Path $InstallDir 'uninstall.exe') '/S' 'Uninstall'
  } else {
    Invoke-Installer 'msiexec.exe' "/x `"$installer`" /qn /norestart /l*v `"$LogDir\uninstall.log`"" 'Uninstall'
  }
  # The NSIS uninstaller relaunches itself from %TEMP%, so wait for its effect.
  $ollama = Join-Path $InstallDir 'ollama.exe'
  $deadline = (Get-Date).AddSeconds(120)
  while ((Test-Path -LiteralPath $ollama) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
  if (Test-Path -LiteralPath $ollama) { throw 'Uninstall left ollama.exe behind' }
  if (Test-Path -LiteralPath (Join-Path $InstallDir 'lib\ollama')) { throw 'Uninstall left lib\ollama behind' }
}

function Get-StageFiles {
  Get-ChildItem -LiteralPath $Stage -Recurse -File | ForEach-Object {
    $_.FullName.Substring($Stage.Length).TrimStart('\')
  }
}

function Assert-Runs($file) {
  $process = Start-Literal $file '--version' -Capture
  $output = $process.StandardOutput.ReadToEnd() + $process.StandardError.ReadToEnd()
  $process.WaitForExit()
  Write-Host $output.Trim()
  if ($process.ExitCode -ne 0) { throw "$file --version exited with $($process.ExitCode)" }
}

function Assert-RuntimePresent {
  $missing = @(Get-StageFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $InstallDir $_)) })
  foreach ($required in @('openjarvis-desktop.exe', 'ollama.exe', 'lib\ollama\llama-server.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $required))) { $missing += $required }
  }
  if ($missing) { throw "Installed runtime is missing: $($missing -join ', ')" }
  Assert-Runs (Join-Path $InstallDir 'ollama.exe')
  Assert-Runs (Join-Path $InstallDir 'lib\ollama\llama-server.exe')
  Step "runtime present in $InstallDir ($(@(Get-StageFiles).Count) runtime files + sidecar)"
}

function Get-Hash($path) { (Get-FileHash -LiteralPath $path).Hash }

function Assert-RuntimeMatchesStage {
  $mismatched = @(Get-StageFiles | Where-Object {
    $installed = Join-Path $InstallDir $_
    -not (Test-Path -LiteralPath $installed) -or (Get-Hash $installed) -ne (Get-Hash (Join-Path $Stage $_))
  })
  if ((Get-Hash (Join-Path $InstallDir 'ollama.exe')) -ne (Get-Hash $Sidecar)) { $mismatched += 'ollama.exe' }
  if ($mismatched) { throw "Update did not replace: $($mismatched -join ', ')" }
  $version = (Get-Item -LiteralPath (Join-Path $InstallDir 'openjarvis-desktop.exe')).VersionInfo.ProductVersion
  if (-not $version.StartsWith($V2Version)) { throw "Installed app version is $version, expected $V2Version" }
  Step "runtime and app match the update ($version)"
}

function Start-StandIn($path) {
  # A copy of PING.EXE that keeps running (and keeps its file locked).
  [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
  [IO.File]::Copy("$env:SystemRoot\System32\PING.EXE", $path)
  Start-Literal $path '-n 900 127.0.0.1'
}

function Start-AppOwnedOllama {
  # Stand-ins for what the app leaves running: the installed `ollama serve`
  # (a packaged file the update must replace while it is locked) and a process
  # executing from lib\ollama, where Ollama's runners live. A model-less
  # llama-server exits at once, so a PING.EXE copy plays the runner.
  $env:OLLAMA_HOST = '127.0.0.1:11535'
  $env:OLLAMA_MODELS = Join-Path $LogDir 'models'
  $serve = Start-Literal (Join-Path $InstallDir 'ollama.exe') 'serve' -Quiet
  $runner = Start-StandIn $script:RunnerStandIn
  Start-Sleep -Seconds 5
  foreach ($p in @($serve, $runner)) {
    if ($p.HasExited) { throw "Lock holder $($p.Id) exited early with $($p.ExitCode)" }
  }
  Step "app-owned ollama.exe ($($serve.Id)) and lib\ollama runner ($($runner.Id)) running"
  return @($serve, $runner)
}

function Assert-TwinsRunning {
  $stopped = @($script:Twins | Where-Object { $_.HasExited })
  if ($stopped) { throw "Installer stopped an Ollama outside the install folder ($twinDir)" }
}

$script:RunnerStandIn = Join-Path $InstallDir 'lib\ollama\openjarvis-runner-standin.exe'

# Both installers resume a previous install location from this key, and the
# MSI's AppSearch overrides INSTALLDIR with it, so require a clean machine.
if (Test-Path -LiteralPath 'HKCU:\Software\openjarvis\OpenJarvis') {
  throw 'HKCU\Software\openjarvis\OpenJarvis exists; run on a machine without OpenJarvis install state'
}

# A rename claims the sibling only if it is still absent. This keeps cleanup
# from removing another directory if it appeared since the checks above.
$reservation = Join-Path (Split-Path -Parent $twinDir) ('.oj-install-test-' + [Guid]::NewGuid())
[IO.Directory]::CreateDirectory($reservation) | Out-Null
try {
  [IO.Directory]::Move($reservation, $twinDir)
} finally {
  if ([IO.Directory]::Exists($reservation)) { [IO.Directory]::Delete($reservation) }
}

$script:Twins = @()
$holders = @()
try {
  $script:Twins += Start-StandIn (Join-Path $twinDir 'ollama.exe')
  $script:Twins += Start-StandIn (Join-Path $twinDir 'lib\ollama\runner.exe')
  Step "an unrelated Ollama runs from the wildcard twin $twinDir"
  Install-Fresh $V1
  Assert-RuntimePresent

  $holders = Start-AppOwnedOllama
  Update-WithUpdaterArgs $V2
  $survivors = @($holders | Where-Object { -not $_.HasExited })
  if ($survivors) { throw "Update left app-owned processes running: $($survivors.Id -join ', ')" }
  Step 'update stopped the app-owned Ollama processes'
  # Not part of the package, so it would keep lib\ollama from being removed.
  Remove-Item -LiteralPath $script:RunnerStandIn -Force
  Assert-RuntimeMatchesStage
  Assert-RuntimePresent

  Uninstall $V2
  Assert-TwinsRunning
  Step 'the Ollama in the wildcard twin folder was left running'
  Step 'fresh install, update and uninstall verified'
} finally {
  @($holders) + $script:Twins | Where-Object { $_ -and -not $_.HasExited } | ForEach-Object { $_.Kill(); $_.WaitForExit() }
  Remove-Item -LiteralPath $script:RunnerStandIn -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $twinDir -Recurse -Force -ErrorAction SilentlyContinue
}
