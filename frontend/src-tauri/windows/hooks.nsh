; Stop the app-owned Ollama before files are replaced or removed; see
; stop-bundled-ollama.ps1. The install folder reaches the script only as its
; working directory, never as script text. If the script cannot stop every
; process, installation stops instead of continuing with locked files.
!define OPENJARVIS_HOOKS_DIR "${__FILEDIR__}"

!macro OPENJARVIS_STOP_BUNDLED_OLLAMA RESTORE_OUTDIR
  InitPluginsDir
  File "/oname=$PLUGINSDIR\stop-bundled-ollama.ps1" "${OPENJARVIS_HOOKS_DIR}\stop-bundled-ollama.ps1"
  ${If} ${FileExists} "$INSTDIR\*.*"
    ${Do}
      SetOutPath "$INSTDIR"
      nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "$PLUGINSDIR\stop-bundled-ollama.ps1"'
      Pop $0
      ; Tauri's sections rely on the output directory they set before this
      ; hook (the install folder when installing, and anywhere else when
      ; uninstalling so the folder can be removed).
      SetOutPath "${RESTORE_OUTDIR}"
      ${If} $0 == "0"
        ${Break}
      ${EndIf}
      DetailPrint "Could not stop the bundled Ollama in $INSTDIR (result: $0)"
      ${If} ${Silent}
        Abort "Could not stop the bundled Ollama in $INSTDIR"
      ${EndIf}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "OpenJarvis could not stop its bundled Ollama in:$\r$\n$INSTDIR$\r$\n$\r$\nClose OpenJarvis and any Ollama running from that folder, then select Retry." /SD IDCANCEL IDRETRY +2
        Abort "Could not stop the bundled Ollama in $INSTDIR"
    ${Loop}
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro OPENJARVIS_STOP_BUNDLED_OLLAMA "$INSTDIR"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro OPENJARVIS_STOP_BUNDLED_OLLAMA "$TEMP"
!macroend
