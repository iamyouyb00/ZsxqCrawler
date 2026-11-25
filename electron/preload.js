const { contextBridge, ipcRenderer } = require("electron");

// 同步获取后端端口，避免前端首个请求发出时端口尚未就绪的竞态。
let backendPort = 8208;
try {
  const port = ipcRenderer.sendSync("get-backend-port-sync");
  if (typeof port === "number" && port > 0) {
    backendPort = port;
  }
} catch (e) {
  // 非 Electron 环境或主进程尚未注册时，退回默认端口
}

contextBridge.exposeInMainWorld("electron", {
  backendPort,
  getBackendPort: () => ipcRenderer.invoke("get-backend-port"),
  getOutputDir: () => ipcRenderer.invoke("get-output-dir"),
  getDataDir: () => ipcRenderer.invoke("get-data-dir"),
  openLocalDatabaseFolder: () => ipcRenderer.invoke("open-local-database-folder"),
  getAutoLaunch: () => ipcRenderer.invoke("get-auto-launch"),
  setAutoLaunch: (enabled) => ipcRenderer.invoke("set-auto-launch", enabled),
  selectDirectory: () => ipcRenderer.invoke("select-directory"),
  selectImportFile: () => ipcRenderer.invoke("select-import-file"),
  onNavigate: (callback) => {
    const listener = (_event, route) => callback(route);
    ipcRenderer.on("navigate-to", listener);
    return () => ipcRenderer.removeListener("navigate-to", listener);
  },
  platform: process.platform,
});
