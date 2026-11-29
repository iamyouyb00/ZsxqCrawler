; ZsxqCrawler upgrade safety gate.
; Never kill by image name. Ask this exact installation to shut down gracefully,
; wait for it and its backend to exit, and only then let the old uninstaller run.
; Pure ASCII to avoid NSIS input-charset issues with macro parsing.

!macro customCheckAppRunning
  Var /GLOBAL ZsxqAppDir
  Var /GLOBAL ZsxqAppPath
  Var /GLOBAL ZsxqWaitSeconds

  !ifdef BUILD_UNINSTALLER
    StrCpy $ZsxqAppDir "$EXEDIR"
  !else
    ReadRegStr $ZsxqAppDir SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" InstallLocation
    ${if} $ZsxqAppDir == ""
      StrCpy $ZsxqAppDir "$INSTDIR"
    ${endif}
  !endif
  StrCpy $ZsxqAppPath "$ZsxqAppDir\${APP_EXECUTABLE_FILENAME}"

  ${if} ${FileExists} "$ZsxqAppPath"
    DetailPrint "Requesting ZsxqCrawler to save data and close..."
    ExecWait '"$ZsxqAppPath" --quit-for-upgrade' $R8
    StrCpy $ZsxqWaitSeconds 0

    zsxq_wait_for_app:
      ${nsProcess::FindProcess} "$ZsxqAppPath" $R9
      ${if} $R9 != 0
        Goto zsxq_app_exited
      ${endif}
      IntOp $ZsxqWaitSeconds $ZsxqWaitSeconds + 1
      ${if} $ZsxqWaitSeconds > 30
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION \
          "ZsxqCrawler is still saving data or waiting for confirmation. Close it completely, then choose Retry." \
          /SD IDCANCEL IDRETRY zsxq_request_quit IDCANCEL zsxq_abort_upgrade
      ${endif}
      Sleep 1000
      Goto zsxq_wait_for_app

    zsxq_request_quit:
      ExecWait '"$ZsxqAppPath" --quit-for-upgrade' $R8
      StrCpy $ZsxqWaitSeconds 0
      Goto zsxq_wait_for_app

    zsxq_app_exited:
      ; A backend left by an older version is not force-killed: it may hold a
      ; SQLite WAL. Abort and ask the user to close it rather than mix versions.
      ${if} ${FileExists} "$ZsxqAppDir\resources\backend\zsxq-backend.exe"
        ${nsProcess::FindProcess} "$ZsxqAppDir\resources\backend\zsxq-backend.exe" $R9
        ${if} $R9 == 0
          MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION \
            "The previous ZsxqCrawler backend is still running. Close it completely, then choose Retry." \
            /SD IDCANCEL IDRETRY zsxq_check_backend IDCANCEL zsxq_abort_upgrade
        ${endif}
      ${endif}
      Goto zsxq_running_check_done

    zsxq_check_backend:
      ${nsProcess::FindProcess} "$ZsxqAppDir\resources\backend\zsxq-backend.exe" $R9
      ${if} $R9 == 0
        Sleep 1000
        Goto zsxq_check_backend
      ${endif}
      Goto zsxq_running_check_done
  ${endif}

  ; Reached by falling off the end of the ${if} block when "$ZsxqAppPath"
  ; is missing: skip the abort label entirely instead of dropping into it.
  Goto zsxq_running_check_done

  ; Reached only from the MessageBox IDCANCEL branches above, i.e. when a
  ; running instance really did block the upgrade.
  zsxq_abort_upgrade:
    SetErrorLevel 2
    Quit

  zsxq_running_check_done:
!macroend
