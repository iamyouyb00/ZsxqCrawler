const { contextBridge, ipcRenderer } = require("electron");

// 同步获取后端端口与 Token，避免首个请求发出时凭据尚未就绪的竞态。
let backendPort = 8208;
let apiToken = "";
try {
  const port = ipcRenderer.sendSync("get-backend-port-sync");
  if (typeof port === "number" && port > 0) {
    backendPort = port;
  }
} catch (e) {
  // 非 Electron 环境或主进程拒绝访问时，退回默认端口且不暴露 Token。
}

try {
  const token = ipcRenderer.sendSync("get-api-token-sync");
  if (typeof token === "string") {
    apiToken = token;
  }
} catch (e) {
  // 非 Electron 环境或主进程尚未注册时保持空 Token。
}

contextBridge.exposeInMainWorld("electron", {
  backendPort,
  apiToken,
  getBackendPort: () => ipcRenderer.invoke("get-backend-port"),
  getOutputDir: () => ipcRenderer.invoke("get-output-dir"),
  getDataDir: () => ipcRenderer.invoke("get-data-dir"),
  openLocalDatabaseFolder: () => ipcRenderer.invoke("open-local-database-folder"),
  openGroupDownloadFolder: (groupId) => ipcRenderer.invoke("open-group-download-folder", groupId),
  getAutoLaunch: () => ipcRenderer.invoke("get-auto-launch"),
  setAutoLaunch: (enabled) => {
    if (typeof enabled !== "boolean") return Promise.resolve(false);
    return ipcRenderer.invoke("set-auto-launch", enabled);
  },
  selectDirectory: () => ipcRenderer.invoke("select-directory"),
  selectImportFile: () => ipcRenderer.invoke("select-import-file"),
  copyText: (text) => ipcRenderer.invoke("copy-text", typeof text === "string" ? text : String(text ?? "")),
  onNavigate: (callback) => {
    if (typeof callback !== "function") return () => {};
    const listener = (_event, route) => {
      if (["/manual", "/terms", "/privacy", "/licenses-notice"].includes(route)) callback(route);
    };
    ipcRenderer.on("navigate-to", listener);
    return () => ipcRenderer.removeListener("navigate-to", listener);
  },
  onBackendExit: (callback) => {
    if (typeof callback !== "function") return () => {};
    const listener = (_event, details) => {
      if (!details || typeof details !== "object") return;
      const validCode = details.code === null || Number.isInteger(details.code);
      const validSignal = details.signal === null || typeof details.signal === "string";
      if (validCode && validSignal) callback({ code: details.code, signal: details.signal });
    };
    ipcRenderer.on("backend-exit", listener);
    return () => ipcRenderer.removeListener("backend-exit", listener);
  },
  platform: process.platform,
});
