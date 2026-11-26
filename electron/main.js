const { app, BrowserWindow, dialog, ipcMain, Menu, shell, Tray } = require("electron");
const { spawn, spawnSync } = require("child_process");
const path = require("path");
const fs = require("fs");
const http = require("http");

let backendProcess = null;
let mainWindow = null;
let tray = null;
let isQuitting = false;
let backendPort = 8208;
let staticServer = null;
let staticServerPort = 0;

function isDev() {
  return !app.isPackaged;
}

/**
 * 数据目录：
 * - 开发环境：仓库根目录
 * - 绿色便携版：portable exe 同级目录（electron-builder 注入 PORTABLE_EXECUTABLE_DIR）
 * - 安装版：exe 所在目录（与绿色版一致，便于查找和整体迁移）
 *   - 若安装目录不可写（如装在 Program Files），自动回退到系统 userData 目录
 */
function getInstallDir() {
  return path.dirname(app.getPath("exe"));
}

function isDirWritable(dir) {
  try {
    fs.accessSync(dir, fs.constants.W_OK);
    return true;
  } catch (e) {
    return false;
  }
}

function getDataDir() {
  if (isDev()) {
    return path.join(__dirname, "..");
  }
  if (process.env.PORTABLE_EXECUTABLE_DIR) {
    return process.env.PORTABLE_EXECUTABLE_DIR;
  }
  const installDir = getInstallDir();
  if (isDirWritable(installDir)) {
    return installDir;
  }
  return app.getPath("userData");
}

/**
 * 把旧 userData 目录中的应用数据迁移到安装目录。
 * 只在目标目录尚无数据、旧目录有数据时执行；采用复制，保留旧数据作为备份。
 */
function migrateLegacyData() {
  if (isDev()) return;
  const target = getDataDir();
  const legacy = app.getPath("userData");
  if (path.resolve(target) === path.resolve(legacy)) return;

  const hasData = (dir) =>
    fs.existsSync(path.join(dir, "output")) || fs.existsSync(path.join(dir, "config.toml"));
  if (hasData(target) || !hasData(legacy)) return;

  try {
    fs.mkdirSync(target, { recursive: true });
    for (const name of ["config.toml", "schedule.toml", "output", "accounts.json"]) {
      const src = path.join(legacy, name);
      if (!fs.existsSync(src)) continue;
      const dst = path.join(target, name);
      if (fs.existsSync(dst)) continue;
      console.log(`迁移历史数据: ${src} -> ${dst}`);
      fs.cpSync(src, dst, { recursive: true, errorOnExist: false, force: false });
    }
    console.log(`历史数据迁移完成，旧目录已保留: ${legacy}`);
  } catch (e) {
    console.error(`历史数据迁移失败（旧目录已保留）: ${e.message}`);
  }
}

function getDatabasesDir() {
  return path.join(getDataDir(), "output", "databases");
}

/** 用系统文件管理器打开本地数据库目录 */
async function openLocalDatabaseFolder() {
  const target = getDatabasesDir();
  try {
    fs.mkdirSync(target, { recursive: true });
    const error = await shell.openPath(target);
    if (error) {
      console.error(`打开本地数据库目录失败: ${error}`);
      dialog.showErrorBox("Open Local Database Folder", error);
      return null;
    }
    return target;
  } catch (e) {
    console.error(`打开本地数据库目录失败: ${e.message}`);
    dialog.showErrorBox("Open Local Database Folder", e.message);
    return null;
  }
}

/** 请求前端跳转到应用内页面（协议、许可等），避免原生弹窗承载长文本 */
function navigateInApp(route) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.webContents.send("navigate-to", route);
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

/** 构建英文原生菜单栏，与其他英文菜单项语言保持一致 */
function buildApplicationMenu() {
  const isMac = process.platform === "darwin";
  const template = [
    ...(isMac
      ? [{ role: "appMenu", label: app.name }]
      : []),
    {
      label: "File",
      submenu: [
        {
          label: "Open Local Database Folder",
          accelerator: "CmdOrCtrl+Shift+D",
          click: () => {
            void openLocalDatabaseFolder();
          },
        },
        ...((process.platform === "win32" || process.platform === "darwin")
          ? [{
              type: "checkbox",
              label: "Auto Start at Login",
              checked: app.getLoginItemSettings().openAtLogin,
              click: (item) => {
                app.setLoginItemSettings({ openAtLogin: item.checked });
                buildApplicationMenu();
              },
            }]
          : []),
        { type: "separator" },
        { role: "quit", label: "Quit" },
      ],
    },
    {
      label: "Edit",
      submenu: [
        { role: "undo", label: "Undo" },
        { role: "redo", label: "Redo" },
        { type: "separator" },
        { role: "cut", label: "Cut" },
        { role: "copy", label: "Copy" },
        { role: "paste", label: "Paste" },
        { role: "selectAll", label: "Select All" },
      ],
    },
    {
      label: "View",
      submenu: [
        { role: "reload", label: "Reload" },
        { role: "forceReload", label: "Force Reload" },
        { role: "toggleDevTools", label: "Toggle Developer Tools" },
        { type: "separator" },
        { role: "resetZoom", label: "Actual Size" },
        { role: "zoomIn", label: "Zoom In" },
        { role: "zoomOut", label: "Zoom Out" },
        { type: "separator" },
        { role: "togglefullscreen", label: "Toggle Full Screen" },
      ],
    },
    {
      label: "Window",
      submenu: [
        { role: "minimize", label: "Minimize" },
        { role: "close", label: "Close" },
      ],
    },
    {
      label: "Help",
      submenu: [
        {
          label: "About",
          click: () => {
            const choice = dialog.showMessageBoxSync(mainWindow, {
              type: "info",
              title: "关于",
              message: "知识星球数据采集器 · 商业版控制台",
              detail: [
                `版本：${app.getVersion()}`,
                `授权：本地授权模式（可在「授权与关于」页查看）`,
                `数据目录：${getDataDir()}`,
                `数据库目录：${getDatabasesDir()}`,
                "",
                "用户协议、隐私政策、开源组件许可均在应用内提供。",
              ].join("\n"),
              buttons: ["用户协议", "隐私政策", "开源组件许可", "关闭"],
              defaultId: 3,
              cancelId: 3,
            });
            const routes = ["/terms", "/privacy", "/licenses-notice"];
            if (choice >= 0 && choice < routes.length) {
              navigateInApp(routes[choice]);
            }
          },
        },
        { type: "separator" },
        { label: "用户协议", click: () => navigateInApp("/terms") },
        { label: "隐私政策", click: () => navigateInApp("/privacy") },
        { label: "开源组件许可", click: () => navigateInApp("/licenses-notice") },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/** 选择可用的托盘/窗口图标：统一使用品牌图标，兼容打包与开发环境 */
function getTrayIconPath() {
  const candidates = [
    !isDev() ? path.join(process.resourcesPath, "assets", "icon.ico") : null,
    path.join(__dirname, "../assets/icon.ico"),
    path.join(__dirname, "../frontend/out/favicon.ico"),
    path.join(__dirname, "../frontend/src/app/favicon.ico"),
  ].filter(Boolean);
  return candidates.find((p) => fs.existsSync(p)) || candidates[candidates.length - 1];
}

/** 从系统托盘恢复主窗口，并恢复任务栏图标 */
function restoreMainWindow() {
  if (!mainWindow) {
    void createWindow();
    return;
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.setSkipTaskbar(false);
  mainWindow.focus();
}

/** 最小化时把主窗口隐藏到系统托盘，并移除任务栏图标 */
function hideWindowToTray() {
  if (!mainWindow) return;
  mainWindow.setSkipTaskbar(true);
  mainWindow.hide();
}

/** 创建系统托盘图标与右键菜单（英文，与原生菜单语言保持一致） */
function createTray() {
  if (tray) return;
  try {
    tray = new Tray(getTrayIconPath());
    tray.setToolTip("知识星球数据采集器");
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: "Show Window", click: () => restoreMainWindow() },
        { type: "separator" },
        { label: "Quit", click: () => app.quit() },
      ])
    );
    tray.on("click", () => {
      if (mainWindow && mainWindow.isVisible()) {
        hideWindowToTray();
      } else {
        restoreMainWindow();
      }
    });
  } catch (e) {
    console.error(`创建系统托盘失败: ${e.message}`);
    tray = null;
  }
}

function getBackendExecutable() {
  if (isDev()) {
    return process.env.PYTHON || "python";
  }
  const exeName = process.platform === "win32" ? "zsxq-backend.exe" : "zsxq-backend";
  return path.join(process.resourcesPath, "backend", exeName);
}

function getBackendCwd() {
  if (isDev()) {
    return path.join(__dirname, "..");
  }
  return path.join(process.resourcesPath, "backend");
}

function isPortAvailable(port) {
  return new Promise((resolve) => {
    const server = require("net").createServer();
    server.once("error", () => resolve(false));
    server.once("listening", () => {
      server.close();
      resolve(true);
    });
    server.listen(port, "127.0.0.1");
  });
}

async function findAvailablePort(startPort) {
  for (let i = 0; i < 100; i++) {
    const candidate = startPort + i;
    if (await isPortAvailable(candidate)) {
      return candidate;
    }
  }
  return startPort;
}

/**
 * 启动窗口前强制清理所有后端进程。
 * 应用已通过 single-instance lock 保证只有一个实例，因此不会误杀本应用的正常后端。
 */
function killExistingBackends() {
  if (process.platform !== "win32") return;
  try {
    spawnSync("taskkill", ["/IM", "zsxq-backend.exe", "/F", "/T"], {
      windowsHide: true,
      stdio: "ignore",
    });
  } catch (e) {
    // ignore
  }
}

function startBackend() {
  return new Promise(async (resolve, reject) => {
    const backendPath = getBackendExecutable();
    const cwd = getBackendCwd();

    if (!isDev() && !fs.existsSync(backendPath)) {
      reject(new Error(`后端可执行文件不存在: ${backendPath}`));
      return;
    }

    backendPort = await findAvailablePort(8208);

    const args = isDev()
      ? [path.join(__dirname, "..", "main.py"), "--port", String(backendPort), "--host", "127.0.0.1"]
      : ["--port", String(backendPort), "--host", "127.0.0.1"];

    const dataDir = getDataDir();
    fs.mkdirSync(dataDir, { recursive: true });

    console.log(`启动后端: ${backendPath} ${args.join(" ")}`);
    console.log(`数据目录: ${dataDir}`);

    backendProcess = spawn(backendPath, args, {
      cwd,
      windowsHide: true,
      stdio: isDev() ? "inherit" : "pipe",
      env: {
        ...process.env,
        ZSXQ_DATA_DIR: dataDir,
        ZSXQ_LOG_DIR: path.join(dataDir, "output", "logs"),
        PYTHONIOENCODING: "utf-8",
      },
    });

    if (!isDev()) {
      backendProcess.stdout.on("data", (data) => {
        console.log(`[backend] ${data}`);
      });
      backendProcess.stderr.on("data", (data) => {
        console.error(`[backend] ${data}`);
      });
    }

    // 等待后端就绪
    let retries = 0;
    let settled = false;
    const maxRetries = 60;
    const checkInterval = setInterval(async () => {
      if (settled) return;
      try {
        const response = await fetch(`http://127.0.0.1:${backendPort}/api/health`);
        if (response.ok && !settled) {
          settled = true;
          clearInterval(checkInterval);
          console.log(`后端已就绪，端口: ${backendPort}`);
          resolve(backendPort);
        }
      } catch (e) {
        // 继续等待
      }
      retries++;
      if (retries >= maxRetries && !settled) {
        settled = true;
        clearInterval(checkInterval);
        reject(new Error("后端启动超时"));
      }
    }, 500);

    backendProcess.on("error", (err) => {
      if (settled) return;
      settled = true;
      clearInterval(checkInterval);
      reject(new Error(`后端进程启动失败: ${err.message}`));
    });

    backendProcess.on("exit", (code) => {
      if (settled) {
        if (code !== 0 && code !== null) {
          console.error(`后端进程异常退出，退出码: ${code}`);
        }
        return;
      }
      settled = true;
      clearInterval(checkInterval);
      reject(new Error(`后端进程提前退出，退出码: ${code}`));
    });
  });
}

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".txt": "text/plain; charset=utf-8",
  ".map": "application/json; charset=utf-8",
};

/**
 * 用本地 HTTP 服务托管 Next.js 静态导出产物。
 * 相比 file://，这样可以正常工作：客户端路由、相对资源路径、CORS。
 */
function startStaticServer() {
  const root = path.resolve(path.join(__dirname, "..", "frontend", "out"));

  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      try {
        const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
        const relPath = urlPath.replace(/^\/+/, "");
        const rootAbs = root;
        let fileAbs = path.resolve(rootAbs, relPath || "index.html");

        // 防止目录穿越
        if (fileAbs !== rootAbs && !fileAbs.startsWith(rootAbs + path.sep)) {
          res.writeHead(403);
          res.end("Forbidden");
          return;
        }

        // 目录 / 无扩展名路由 → index.html
        if (!fs.existsSync(fileAbs) || fs.statSync(fileAbs).isDirectory()) {
          if (fs.existsSync(path.join(fileAbs, "index.html"))) {
            fileAbs = path.join(fileAbs, "index.html");
          } else if (fs.existsSync(`${fileAbs}.html`)) {
            fileAbs = `${fileAbs}.html`;
          } else {
            res.writeHead(404);
            res.end("Not found");
            return;
          }
        }

        const ext = path.extname(fileAbs).toLowerCase();
        res.writeHead(200, {
          "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
          "Cache-Control": ext === ".html" ? "no-cache" : "public, max-age=3600",
        });
        fs.createReadStream(fileAbs).pipe(res);
      } catch (err) {
        console.error("静态服务错误:", err);
        res.writeHead(500);
        res.end("Server error");
      }
    });

    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      staticServer = server;
      staticServerPort = server.address().port;
      console.log(`前端静态服务已启动: http://127.0.0.1:${staticServerPort}`);
      resolve(staticServerPort);
    });
  });
}

async function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      preload: path.join(__dirname, "preload.js"),
    },
    icon: getTrayIconPath(),
    title: "知识星球数据采集器",
  });

  if (isDev()) {
    // 开发模式：加载 Next.js dev server（前端需先 npm run dev）
    const devUrl = process.env.ELECTRON_START_URL || "http://localhost:3060";
    console.log(`加载开发页面: ${devUrl}`);
    await mainWindow.loadURL(devUrl).catch(async (err) => {
      console.warn(`无法加载 ${devUrl}: ${err.message}，尝试加载构建产物`);
      const port = await startStaticServer();
      await mainWindow.loadURL(`http://127.0.0.1:${port}/console`);
    });
    mainWindow.webContents.openDevTools();
  } else {
    const port = await startStaticServer();
    await mainWindow.loadURL(`http://127.0.0.1:${port}/console`);
  }

  mainWindow.on("minimize", (event) => {
    event.preventDefault();
    hideWindowToTray();
  });

  mainWindow.on("close", (event) => {
    // app.quit()（托盘 Quit / 菜单退出）触发的关闭不再询问
    if (isQuitting) return;
    event.preventDefault();
    void dialog.showMessageBox(mainWindow, {
      type: "question",
      buttons: ["最小化到托盘", "退出程序", "取消"],
      defaultId: 0,
      cancelId: 2,
      title: "关闭窗口",
      message: "要退出程序，还是最小化到系统托盘？",
      detail: "最小化后程序继续在后台运行，可通过托盘图标恢复。",
    }).then(({ response }) => {
      if (response === 0) {
        hideWindowToTray();
      } else if (response === 1) {
        isQuitting = true;
        app.quit();
      }
    });
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

function stopAll() {
  if (backendProcess) {
    const pid = backendProcess.pid;
    try {
      if (process.platform === "win32" && pid) {
        // PyInstaller onefile 会派生子进程，必须同步结束整个进程树，
        // 否则应用退出后后端仍占用端口。spawnSync 保证退出前完成清理。
        spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], {
          windowsHide: true,
          stdio: "ignore",
        });
      } else if (pid) {
        backendProcess.kill();
      }
    } catch (e) {
      // ignore
    }
    backendProcess = null;
  }
  if (staticServer) {
    try {
      staticServer.close();
    } catch (e) {
      // ignore
    }
    staticServer = null;
  }
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();

if (!gotSingleInstanceLock) {
  // 已经有一个实例在运行：立即退出，避免两个后端同时写数据库。
  app.quit();
} else {
  app.on("second-instance", () => {
    restoreMainWindow();
  });

  app.whenReady().then(async () => {
    try {
      buildApplicationMenu();
      createTray();
      killExistingBackends();
      migrateLegacyData();
      await startBackend();
      await createWindow();
    } catch (err) {
      console.error("启动失败:", err);
      dialog.showErrorBox("启动失败", `后端服务启动失败: ${err.message}`);
      app.quit();
    }
  });
}

app.on("window-all-closed", () => {
  stopAll();
  app.quit();
});

app.on("before-quit", () => {
  isQuitting = true;
  if (tray) {
    tray.destroy();
    tray = null;
  }
  stopAll();
});

app.on("will-quit", () => {
  stopAll();
});

process.on("exit", () => {
  stopAll();
});

app.on("activate", () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    void createWindow();
  } else {
    restoreMainWindow();
  }
});

// 处理 IPC 通信
// 同步接口：preload 在页面脚本执行前调用，确保首个 API 请求就拿到正确端口。
ipcMain.on("get-backend-port-sync", (event) => {
  event.returnValue = backendPort;
});

ipcMain.handle("get-backend-port", () => {
  return backendPort;
});

ipcMain.handle("get-output-dir", () => {
  return path.join(getDataDir(), "output");
});

ipcMain.handle("get-data-dir", () => {
  return getDataDir();
});

ipcMain.handle("open-local-database-folder", () => {
  return openLocalDatabaseFolder();
});

ipcMain.handle("get-auto-launch", () => {
  if (process.platform !== "win32" && process.platform !== "darwin") return false;
  return app.getLoginItemSettings().openAtLogin;
});

ipcMain.handle("set-auto-launch", (_event, enabled) => {
  if (process.platform !== "win32" && process.platform !== "darwin") return false;
  app.setLoginItemSettings({ openAtLogin: !!enabled });
  buildApplicationMenu();
  return app.getLoginItemSettings().openAtLogin;
});

ipcMain.handle("select-import-file", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    title: "选择导入数据包",
    filters: [
      { name: "ZIP 数据包", extensions: ["zip"] },
      { name: "所有文件", extensions: ["*"] },
    ],
    properties: ["openFile"],
  });
  return result.canceled || !result.filePaths.length ? null : result.filePaths[0];
});

ipcMain.handle("select-directory", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory"],
  });
  return result.canceled ? null : result.filePaths[0];
});
