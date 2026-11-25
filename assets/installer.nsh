; 自定义安装前处理：若应用或后端仍在运行，强制关闭后再继续安装。
; 只在安装段的 CHECK_APP_RUNNING 钩子中执行，避免在 electron-builder 生成卸载器时误触发。
!ifndef nsProcess::FindProcess
  !include "nsProcess.nsh"
!endif

!macro ZSXQ_FORCE_KILL_IF_RUNNING _PROC_NAME
  ${nsProcess::FindProcess} "${_PROC_NAME}" $R0
  ${If} $R0 == 0
    DetailPrint "检测到 ${_PROC_NAME} 正在运行，正在强制关闭..."
    ; /F 强制终止，/T 连同子进程树一起终止（Electron 主进程与后端子进程）
    ExecWait 'taskkill.exe /F /T /IM "${_PROC_NAME}"' $R1
    Sleep 1000
    ; 复查：若仍无法关闭才提示用户手动处理
    ${nsProcess::FindProcess} "${_PROC_NAME}" $R0
    ${If} $R0 == 0
      MessageBox MB_ICONSTOP|MB_TOPMOST|MB_SETFOREGROUND|MB_OK \
        "无法自动关闭 ${_PROC_NAME}，请手动结束该进程后重试安装。" \
        /SD IDOK
      SetErrorLevel 2
      Quit
    ${Else}
      DetailPrint "已关闭 ${_PROC_NAME}"
    ${EndIf}
  ${EndIf}
!macroend

!macro customCheckAppRunning
  !insertmacro ZSXQ_FORCE_KILL_IF_RUNNING "${APP_EXECUTABLE_FILENAME}"
  !insertmacro ZSXQ_FORCE_KILL_IF_RUNNING "zsxq-backend.exe"
!macroend
