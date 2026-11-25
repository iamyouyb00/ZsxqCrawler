; Custom pre-install handling: force-close app and backend processes before install.
; Pure ASCII to avoid any NSIS input-charset issues with macro parsing.

!macro ZSXQ_KILL_PROCESSES
  DetailPrint "Closing running ZsxqCrawler processes..."
  nsExec::Exec 'taskkill.exe /F /T /IM "${APP_EXECUTABLE_FILENAME}"'
  Pop $R0
  nsExec::Exec 'taskkill.exe /F /T /IM "zsxq-backend.exe"'
  Pop $R0
  Sleep 800
  DetailPrint "Process cleanup done."
!macroend

!macro customCheckAppRunning
  !insertmacro ZSXQ_KILL_PROCESSES
!macroend

!macro preInit
  !insertmacro ZSXQ_KILL_PROCESSES
!macroend
