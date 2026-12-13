# Talk to Jarvis: press Enter, speak in English, pause - he answers out loud.
Set-Location (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$env:JARVIS_SKIP_MODEL_PICK = "1"
uv run jarvis chat --voice --persona butler @args
