; 自定义安装前处理：无条件强制关闭应用与后端进程后再继续安装。
; 不做进程检测（nsProcess/tasklist 对中文进程名匹配不可靠，容易误判"仍在运行"
; 而错误地弹框中止安装）。直接 taskkill，进程不存在时 taskkill 返回失败即可忽略。
; 只在安装段的 CHECK_APP_RUNNING 钩子中执行，避免在 electron-builder 生成卸载器时误触发。

!macro customCheckAppRunning
  DetailPrint "正在检查并关闭已运行的知识星球数据采集器相关进程..."
  ; /F 强制终止，/T 连同子进程树一起终止（Electron 主进程与后端子进程）
  ; 进程不存在时 taskkill 会输出"错误: 没有找到进程"，直接忽略即可
  nsExec::Exec 'taskkill.exe /F /T /IM "${APP_EXECUTABLE_FILENAME}"'
  Pop $R0
  nsExec::Exec 'taskkill.exe /F /T /IM "zsxq-backend.exe"'
  Pop $R0
  Sleep 800
  DetailPrint "进程清理完成，继续安装。"
!macroend
