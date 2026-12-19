# Installs "My Jarvis" (English-speaking British butler) on Windows.
# Run in PowerShell from inside the OpenJarvis checkout:
#   powershell -ExecutionPolicy Bypass -File my-jarvis\install.ps1
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
Set-Location $Repo
$Model = (Select-String -Path "$Here\config.toml" -Pattern '^default_model\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value

Write-Host "==> 1/5  uv"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> 2/5  OpenJarvis + voice packages"
uv sync --extra speech --extra voice

Write-Host "==> 3/5  espeak-ng"
if (-not (Get-Command espeak-ng -ErrorAction SilentlyContinue)) {
  try { winget install --id eSpeak-NG.eSpeak-NG -e --accept-source-agreements --accept-package-agreements } catch { Write-Host "   espeak-ng could not be installed automatically (optional)." }
}

Write-Host "==> 4/5  Ollama + model $Model"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
  $env:Path = "$env:LOCALAPPDATA\Programs\Ollama;$env:Path"
}
# Make sure the Ollama server is running before downloading the model
try { ollama list | Out-Null } catch { }
if ($LASTEXITCODE -ne 0) { Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep -Seconds 5 }
ollama pull $Model

Write-Host "==> 5/5  Butler persona + config"
$Conf = (uv run python -c "from openjarvis.core.paths import get_config_dir; print(get_config_dir())").Trim()
New-Item -ItemType Directory -Force -Path "$Conf\personas\butler" | Out-Null
if (Test-Path "$Conf\config.toml") { Copy-Item "$Conf\config.toml" "$Conf\config.toml.bak" -Force }
Copy-Item "$Here\config.toml" "$Conf\config.toml" -Force
Copy-Item "$Here\personas\butler\SOUL.md","$Here\personas\butler\USER.md" "$Conf\personas\butler\" -Force
if (-not (Test-Path "$Conf\personas\butler\MEMORY.md")) { Copy-Item "$Here\personas\butler\MEMORY.md" "$Conf\personas\butler\" }

# Desktop shortcut "Jarvis"
$Desktop = [Environment]::GetFolderPath("Desktop")
$Shell = New-Object -ComObject WScript.Shell
$Lnk = $Shell.CreateShortcut("$Desktop\Jarvis.lnk")
$Lnk.TargetPath = "$Here\Jarvis-Starten.bat"
$Lnk.WorkingDirectory = $Repo
$Lnk.Save()

Write-Host ""
Write-Host "Done. Double-click 'Jarvis' on your desktop to start him."
