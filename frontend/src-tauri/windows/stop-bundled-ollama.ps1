# Stop the Ollama that OpenJarvis runs from its install folder before the
# installer replaces or removes those files. Installed ollama.exe and its
# lib\ollama runners stay locked while they run, and app versions released
# before the full runtime was bundled do not stop them before updating.
#
# The installers start this script with the install folder as the working
# directory, so the folder is only ever data: it is never part of script text
# and paths are compared literally (no wildcards). A separately installed
# Ollama is never touched. Exits non-zero if any process is still running, so
# the installer stops before replacing locked files.
$ErrorActionPreference = 'Stop'
$installDir = [IO.Path]::GetFullPath([Environment]::CurrentDirectory).TrimEnd('\') + '\'
$ollamaExe = $installDir + 'ollama.exe'
$runnerDir = $installDir + 'lib\ollama\'
$ignoreCase = [StringComparison]::OrdinalIgnoreCase

function Get-BundledOllama {
  @(Get-CimInstance Win32_Process | Where-Object {
      $path = $_.ExecutablePath
      $path -and ($path.Equals($ollamaExe, $ignoreCase) -or $path.StartsWith($runnerDir, $ignoreCase))
    })
}

try {
  foreach ($process in Get-BundledOllama) {
    Write-Output "Stopping $($process.ExecutablePath) ($($process.ProcessId))"
    Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
  }
  $deadline = [DateTime]::UtcNow.AddSeconds(15)
  do {
    $remaining = Get-BundledOllama
    if (-not $remaining) { exit 0 }
    Start-Sleep -Milliseconds 250
  } while ([DateTime]::UtcNow -lt $deadline)
  foreach ($process in $remaining) {
    Write-Output "Still running: $($process.ExecutablePath) ($($process.ProcessId))"
  }
} catch {
  Write-Output "Could not stop the bundled Ollama: $_"
}
exit 1
