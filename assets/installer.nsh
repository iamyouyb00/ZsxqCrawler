; 自定义安装前检测：应用或后端仍在运行时直接提示并中止安装。
; 只在安装段的 CHECK_APP_RUNNING 钩子中执行，避免在 electron-builder 生成卸载器时误触发。
!ifndef nsProcess::FindProcess
  !include "nsProcess.nsh"
!endif

!macro ZSXQ_ABORT_IF_RUNNING _SUFFIX
  ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
  ${If} $R0 == 0
    Goto zsxq_running_${_SUFFIX}
  ${EndIf}

  ${nsProcess::FindProcess} "zsxq-backend.exe" $R0
  ${If} $R0 == 0
    Goto zsxq_running_${_SUFFIX}
  ${EndIf}

  Goto zsxq_done_${_SUFFIX}

zsxq_running_${_SUFFIX}:
  MessageBox MB_ICONSTOP|MB_TOPMOST|MB_SETFOREGROUND|MB_OK \
    "知识星球数据采集器或后端服务仍在运行，无法安装。$\r$\n请先从系统托盘退出应用，并确认 zsxq-backend.exe 已结束后重新安装。" \
    /SD IDOK
  SetErrorLevel 2
  Quit

zsxq_done_${_SUFFIX}:
!macroend

!macro customCheckAppRunning
  !insertmacro ZSXQ_ABORT_IF_RUNNING installcheck
!macroend
