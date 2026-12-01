const { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, shell, Tray } = require("electron");
const crypto = require("crypto");
const { spawn, spawnSync } = require("child_process");
const path = require("path");
const fs = require("fs");
const http = require("http");
const { migrateData, DATA_NAMES } = require("./data-migration");
const {
  getContentSecurityPolicy, getInlineScriptHashes, getTrustedOrigin, getGroupDownloadsDir,
  isAllowedNavigationRoute, isSafeExternalUrl, isValidGroupId,
} = require("./security");
const { createAutoLaunch } = require("./auto-launch");

// 每次应用启动生成独立凭据，只通过 preload 注入受信任页面并传给本地后端。
const backendToken = crypto.randomBytes(32).toString("hex");

let backendProcess = null;
let mainWindow = null;
let tray = null;
let isQuitting = false;
let backendPort = 8208;
let staticServer = null;
let staticServerPort = 0;
let trustedRendererOrigin = "";
let backendReady = false;
let backendStopping = false;
let shutdownPromise = null;
let shutdownComplete = false;
let windowCreationPromise = null;

const BACKEND_START_TIMEOUT_MS = 30_000;
const BACKEND_HEALTH_TIMEOUT_MS = 1_500;
const BACKEND_SHUTDOWN_TIMEOUT_MS = 10_000;

function isDev() {
  return !app.isPackaged;
}

let autoLaunchHandle = null;

/** 懒加载：app.getPath("userData") 需要在 app 初始化之后取，懒加载同时保证只有一个实例。 */
function autoLaunch() {
  if (!autoLaunchHandle) {
    autoLaunchHandle = createAutoLaunch({ app, isDev: isDev() });
  }
  return autoLaunchHandle;
}

/** 精确匹配当前渲染器 origin，不信任其他本机端口或路径。 */
function setTrustedRendererUrl(rawUrl) {
  const origin = getTrustedOrigin(rawUrl);
  if (!origin) throw new Error(`页面地址仅允许 localhost/127.0.0.1: ${rawUrl}`);
  trustedRendererOrigin = origin;
  console.log(`受信任页面 origin: ${trustedRendererOrigin}`);
}

function isTrustedRendererUrl(rawUrl) {
  return !!trustedRendererOrigin && getTrustedOrigin(rawUrl) === trustedRendererOrigin;
}

/** 主窗口创建前也必须安全返回 false；子框架和其他 WebContents 一律拒绝。 */
function isTrustedIpcEvent(event) {
  if (!mainWindow || mainWindow.isDestroyed() || !event) return false;
  const webContents = mainWindow.webContents;
  if (!webContents || webContents.isDestroyed()) return false;
  try {
    if (event.sender !== webContents || event.senderFrame !== webContents.mainFrame) return false;
    return isTrustedRendererUrl(event.senderFrame.url);
  } catch {
    return false;
  }
}

/**
 * 数据目录：
 * - 开发环境：与安装版共用 userData，避免同一份数据被拆成仓库根目录和 userData 两份
 * - 绿色便携版：portable exe 同级目录
 * - 安装版：Electron userData，避免写入 Program Files 或安装目录
 *
 * 开发模式历史上写仓库根目录，导致 `npm run dev` 和安装版各自维护一份互不包含的库
 * （话题、已入库图片、图片入库进度都分裂）。这里让开发模式也落到 userData，
 * 两种启动方式读写同一份数据；仓库根目录的旧数据由 `migrateLegacyData()` 并入
 * （见该函数：开发模式把仓库根目录作为最后一个候选，并按逐项规则只补缺）。
 */
function getDataDir() {
  if (process.env.PORTABLE_EXECUTABLE_DIR) {
    return process.env.PORTABLE_EXECUTABLE_DIR;
  }
  // electron-builder portable 通常注入环境变量；重命名便携包时按文件名兜底。
  if (/-portable(?:\.exe)?$/i.test(path.basename(app.getPath("exe")))) {
    return path.dirname(app.getPath("exe"));
  }
  return app.getPath("userData");
}

/** 逐项迁移全部候选旧目录；任何目标标记文件都不会阻止其余数据迁移。 */
function migrateLegacyData() {
  const target = getDataDir();
  const candidates = [app.getPath("userData"), path.dirname(app.getPath("exe"))];
  // 开发模式此前的数据落在仓库根目录（旧 getDataDir 的返回值）。不并入的话，
  // 升级到「开发与安装版共用 userData」后 `npm run dev` 看起来就像数据丢失。
  // 候选按优先级排列：userData / exe 目录里已有的数据优先，仓库根目录只补缺。
  //
  // 仓库根目录里的 `images/` 是版本库中的文档截图，不是用户数据
  // （真实图片缓存在 `output/databases/<群ID>/images/`），必须排除，
  // 否则会把仓库截图塞进 userData。
  const repoDataNames = DATA_NAMES.filter((name) => name !== "images");
  const sources = isDev()
    ? [...candidates, { path: path.join(__dirname, ".."), names: repoDataNames }]
    : candidates;
  const result = migrateData({ target, sources });
  console.log(`历史数据逐项迁移完成: ${JSON.stringify(result)}；旧目录均已保留`);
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

/** 只允许打开当前群组固定下载目录，拒绝路径穿越与任意路径访问。 */
async function openGroupDownloadFolder(groupId) {
  if (!isValidGroupId(groupId)) {
    console.warn("拒绝打开非法群组下载目录");
    return null;
  }
  try {
    const target = getGroupDownloadsDir(getDatabasesDir(), groupId);
    fs.mkdirSync(target, { recursive: true });
    const error = await shell.openPath(target);
    if (error) {
      console.error(`打开群组下载目录失败: ${error}`);
      dialog.showErrorBox("Open Group Download Folder", error);
      return null;
    }
    return target;
  } catch (e) {
    console.error(`打开群组下载目录失败: ${e.message}`);
    dialog.showErrorBox("Open Group Download Folder", e.message);
    return null;
  }
}

/** 请求前端跳转到应用内页面（协议、许可等），避免原生弹窗承载长文本 */
function navigateInApp(route) {
  if (!isAllowedNavigationRoute(route)) {
    console.warn(`拒绝非法应用内导航: ${route}`);
    return;
  }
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
              enabled: autoLaunch().status().supported,
              checked: autoLaunch().status().enabled,
              click: (item) => {
                autoLaunch().apply(item.checked);
                // 重建成注册项里的真实状态，避免勾选态和系统状态不一致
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
              message: "知识星球数据采集器",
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
        { label: "使用手册", click: () => navigateInApp("/manual") },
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

/** 可选 vendor 的 ffmpeg 仅通过子进程 PATH 暴露；后端继续使用 shutil.which("ffmpeg")。 */
function getVendoredFfmpegPath() {
  if (isDev()) return "";
  const osName = process.platform === "win32" ? "win" : process.platform === "darwin" ? "mac" : "linux";
  const executable = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  const candidate = path.join(
    process.resourcesPath, "vendor", "ffmpeg", `${osName}-${process.arch}`, executable
  );
  return fs.existsSync(candidate) ? candidate : "";
}

function getBackendEnvironment(dataDir) {
  const env = {
    ...process.env,
    ZSXQ_DATA_DIR: dataDir,
    ZSXQ_API_TOKEN: backendToken,
    ZSXQ_LOG_DIR: path.join(dataDir, "output", "logs"),
    PYTHONIOENCODING: "utf-8",
  };
  const ffmpeg = getVendoredFfmpegPath();
  if (ffmpeg) {
    const pathKey = process.platform === "win32" ? "Path" : "PATH";
    env[pathKey] = `${path.dirname(ffmpeg)}${path.delimiter}${env[pathKey] || ""}`;
    env.ZSXQ_FFMPEG_PATH = ffmpeg;
    console.log(`使用随包 ffmpeg: ${ffmpeg}`);
  }
  return env;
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

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function fetchWithTimeout(url, options = {}, timeoutMs = BACKEND_HEALTH_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

/** 仅允许清理本次 spawn 返回的 PID 及其子进程，绝不按映像名全局匹配。 */
function forceTerminateBackend(child) {
  if (!child || child.pid == null) return;
  try {
    if (process.platform === "win32") {
      const result = spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
        timeout: 5_000,
      });
      if (result.error) console.error(`清理后端进程树失败: ${result.error.message}`);
    } else {
      // A separate process group lets shutdown clean up only this backend and its
      // ffmpeg children, never unrelated processes with the same image name.
      try { process.kill(-child.pid, "SIGTERM"); } catch (_) { child.kill("SIGTERM"); }
    }
  } catch (err) {
    console.error(`清理后端进程失败: ${err.message}`);
  }
}

function waitForBackendExit(child, timeoutMs) {
  if (!child || child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    let timer;
    const finish = (exited) => {
      clearTimeout(timer);
      child.removeListener("exit", onExit);
      resolve(exited);
    };
    const onExit = () => finish(true);
    child.once("exit", onExit);
    timer = setTimeout(() => finish(false), Math.max(0, timeoutMs));
  });
}

async function startBackend() {
  if (backendProcess) return backendPort;

  const deadline = Date.now() + BACKEND_START_TIMEOUT_MS;
  const backendPath = getBackendExecutable();
  const cwd = getBackendCwd();

  if (!isDev() && !fs.existsSync(backendPath)) {
    throw new Error(`后端可执行文件不存在: ${backendPath}`);
  }

  backendPort = await findAvailablePort(8208);
  const args = isDev()
    ? [path.join(__dirname, "..", "main.py"), "--port", String(backendPort), "--host", "127.0.0.1"]
    : ["--port", String(backendPort), "--host", "127.0.0.1"];
  const dataDir = getDataDir();
  fs.mkdirSync(dataDir, { recursive: true });

  console.log(`启动后端: ${backendPath} ${args.join(" ")}`);
  console.log(`数据目录: ${dataDir}`);

  const child = spawn(backendPath, args, {
    cwd,
    windowsHide: true,
    detached: process.platform !== "win32",
    stdio: isDev() ? "inherit" : "pipe",
    env: getBackendEnvironment(dataDir),
  });
  backendProcess = child;
  backendReady = false;

  if (child.stdout) child.stdout.on("data", (data) => console.log(`[backend] ${data}`));
  if (child.stderr) child.stderr.on("data", (data) => console.error(`[backend] ${data}`));

  let rejectStartup;
  const startupFailure = new Promise((_, reject) => { rejectStartup = reject; });
  // 已完成后保留监听器，用于识别运行期意外退出；启动失败路径由下方统一清理。
  startupFailure.catch(() => {});
  child.once("error", (err) => {
    rejectStartup(new Error(`后端进程启动失败: ${err.message}`));
  });
  child.once("exit", (code, signal) => {
    rejectStartup(new Error(`后端进程提前退出，退出码: ${code}, 信号: ${signal}`));
    if (backendProcess === child && backendReady && !backendStopping && !isQuitting) {
      console.error(`后端进程异常退出，退出码: ${code}, 信号: ${signal}`);
      if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.webContents.isDestroyed()) {
        mainWindow.webContents.send("backend-exit", { code, signal });
      }
    }
  });

  try {
    while (Date.now() < deadline) {
      if (child.exitCode !== null || child.signalCode !== null) {
        throw new Error(`后端进程提前退出，退出码: ${child.exitCode}, 信号: ${child.signalCode}`);
      }
      const remainingMs = deadline - Date.now();
      try {
        const response = await Promise.race([
          fetchWithTimeout(`http://127.0.0.1:${backendPort}/api/health`, {
            headers: { "X-API-Token": backendToken },
          }, Math.min(BACKEND_HEALTH_TIMEOUT_MS, remainingMs)),
          startupFailure,
        ]);
        if (response.body) await response.body.cancel().catch(() => {});
        if (response.ok) {
          backendReady = true;
          console.log(`后端已就绪，端口: ${backendPort}`);
          return backendPort;
        }
      } catch (err) {
        if (err.name === "AbortError" || err instanceof TypeError) {
          // 单次探测超时或连接失败：在总体 deadline 内继续重试。
        } else {
          throw err;
        }
      }
      await delay(Math.min(250, Math.max(0, deadline - Date.now())));
    }
    throw new Error(`后端启动超时（${BACKEND_START_TIMEOUT_MS / 1000} 秒）`);
  } catch (err) {
    if (backendProcess === child) backendProcess = null;
    forceTerminateBackend(child);
    await waitForBackendExit(child, 2_000);
    throw err;
  }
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

function startStaticServer() {
  const root = path.resolve(path.join(__dirname, "..", "frontend", "out"));

  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      try {
        if (req.method !== "GET" && req.method !== "HEAD") {
          res.writeHead(405, { Allow: "GET, HEAD" });
          res.end("Method not allowed");
          return;
        }
        const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
        if (urlPath.includes("\0")) {
          res.writeHead(400);
          res.end("Bad request");
          return;
        }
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
        const inlineScripts = ext === ".html" && !isDev()
          ? getInlineScriptHashes(fs.readFileSync(fileAbs, "utf8"))
          : [];
        res.writeHead(200, {
          "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
          "Cache-Control": ext === ".html" ? "no-cache" : "public, max-age=3600",
          "Content-Security-Policy": getContentSecurityPolicy({ dev: isDev(), inlineScripts, backendPort }),
          "X-Content-Type-Options": "nosniff",
          "Referrer-Policy": "no-referrer",
          "Cross-Origin-Resource-Policy": "same-origin",
          "Cross-Origin-Opener-Policy": "same-origin",
          "X-Frame-Options": "DENY",
          "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        });
        if (req.method === "HEAD") {
          res.end();
          return;
        }
        fs.createReadStream(fileAbs).pipe(res);
      } catch (err) {
        if (err instanceof URIError) {
          res.writeHead(400);
          res.end("Bad request");
          return;
        }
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

async function createWindowOnce() {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      preload: path.join(__dirname, "preload.js"),
    },
    icon: getTrayIconPath(),
    title: "知识星球数据采集器",
  });

  const webContents = mainWindow.webContents;
  // 默认拒绝摄像头、麦克风、地理位置、剪贴板等渲染器权限请求。
  webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  webContents.session.setPermissionCheckHandler(() => false);
  webContents.setWindowOpenHandler(({ url }) => {
    if (!isSafeExternalUrl(url)) return { action: "deny" };
    void shell.openExternal(url);
    return { action: "deny" };
  });

  // 主框架只能留在当前精确 origin；子框架导航全部拒绝。
  const preventUntrustedNavigation = (event, url) => {
    if (event.senderFrame !== webContents.mainFrame || !isTrustedRendererUrl(url)) {
      event.preventDefault();
    }
  };
  webContents.on("will-navigate", preventUntrustedNavigation);
  webContents.on("will-redirect", preventUntrustedNavigation);
  webContents.on("will-frame-navigate", preventUntrustedNavigation);

  if (isDev()) {
    // 开发模式：仅加载本机 Next.js dev server（前端需先 npm run dev）。
    const devUrl = process.env.ELECTRON_START_URL || "http://localhost:3060";
    setTrustedRendererUrl(devUrl);
    console.log(`加载开发页面: ${devUrl}`);
    try {
      await mainWindow.loadURL(devUrl);
    } catch (err) {
      console.warn(`无法加载 ${devUrl}: ${err.message}，尝试加载构建产物`);
      const port = await startStaticServer();
      const fallbackUrl = `http://127.0.0.1:${port}/console`;
      // 回退后必须同步信任边界，preload 的同步 IPC 才能取得新 origin 的凭据。
      setTrustedRendererUrl(fallbackUrl);
      await mainWindow.loadURL(fallbackUrl);
    }
    mainWindow.webContents.openDevTools();
  } else {
    const port = await startStaticServer();
    const appUrl = `http://127.0.0.1:${port}/console`;
    setTrustedRendererUrl(appUrl);
    await mainWindow.loadURL(appUrl);
  }

  mainWindow.on("minimize", (event) => {
    event.preventDefault();
    hideWindowToTray();
  });

  mainWindow.on("close", (event) => {
    // app.quit()（托盘 Quit / 菜单退出）触发的关闭不再询问
    if (isQuitting) return;
    event.preventDefault();
    const closingWindow = mainWindow;
    void dialog.showMessageBox(closingWindow, {
      type: "question",
      buttons: ["最小化到托盘", "退出程序", "取消"],
      defaultId: 0,
      cancelId: 2,
      title: "关闭窗口",
      message: "要退出程序，还是最小化到系统托盘？",
      detail: "最小化后程序继续在后台运行，可通过托盘图标恢复。",
    }).then(({ response }) => {
      // A stale dialog must never hide or quit a newer window.
      if (isQuitting || mainWindow !== closingWindow || closingWindow.isDestroyed()) return;
      if (response === 0) {
        hideWindowToTray();
      } else if (response === 1) {
        isQuitting = true;
        app.quit();
      }
    }).catch((err) => console.warn(`关闭确认框失败: ${err.message}`));
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

function createWindow() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    restoreMainWindow();
    return Promise.resolve();
  }
  if (isQuitting || shutdownComplete) return Promise.resolve();
  if (!windowCreationPromise) {
    windowCreationPromise = createWindowOnce().finally(() => { windowCreationPromise = null; });
  }
  return windowCreationPromise;
}

async function stopBackendGracefully() {
  const child = backendProcess;
  backendStopping = true;
  try {
    if (child && child.exitCode === null && child.signalCode === null) {
      const deadline = Date.now() + BACKEND_SHUTDOWN_TIMEOUT_MS;
      try {
        const response = await fetchWithTimeout(
          `http://127.0.0.1:${backendPort}/api/shutdown`,
          {
            method: "POST",
            headers: { "X-API-Token": backendToken },
          },
          Math.min(3_000, BACKEND_SHUTDOWN_TIMEOUT_MS)
        );
        if (response.body) await response.body.cancel().catch(() => {});
        if (!response.ok) {
          console.warn(`后端优雅关闭返回 HTTP ${response.status}，将在期限内等待进程退出`);
        }
      } catch (err) {
        // 旧版后端没有该端点或已断连：仍等待剩余时间，再按本实例 PID 兜底。
        console.warn(`后端优雅关闭请求未完成: ${err.message}`);
      }

      const exited = await waitForBackendExit(child, deadline - Date.now());
      if (!exited) {
        console.warn(`后端 ${BACKEND_SHUTDOWN_TIMEOUT_MS / 1000} 秒内未退出，清理本实例进程树`);
        forceTerminateBackend(child);
        await waitForBackendExit(child, 2_000);
      }
    }
  } finally {
    if (backendProcess === child) backendProcess = null;
    backendReady = false;
    backendStopping = false;
  }
}

function stopStaticServer() {
  if (!staticServer) return;
  try {
    staticServer.close();
  } catch (err) {
    console.error(`关闭静态服务失败: ${err.message}`);
  }
  staticServer = null;
  staticServerPort = 0;
}

async function shutdownApplication() {
  await stopBackendGracefully();
  stopStaticServer();
}

/** process exit 无法等待异步清理，仅作为本实例 PID 的最后兜底。 */
function stopAllSynchronously() {
  const child = backendProcess;
  if (child) {
    forceTerminateBackend(child);
    backendProcess = null;
  }
  stopStaticServer();
}

function beginShutdown() {
  if (shutdownComplete) return;
  isQuitting = true;
  if (tray) {
    tray.destroy();
    tray = null;
  }
  if (!shutdownPromise) shutdownPromise = shutdownApplication();
  void shutdownPromise
    .catch((err) => console.error(`应用退出清理失败: ${err.message}`))
    .finally(() => {
      shutdownComplete = true;
      app.quit();
    });
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();

if (!gotSingleInstanceLock) {
  // 已经有一个实例在运行：立即退出，避免两个后端同时写数据库。
  app.quit();
} else {
  app.on("second-instance", (_event, argv) => {
    if (argv.includes("--quit-for-upgrade")) {
      console.log("收到升级安装器退出请求，开始优雅关闭后端与 ffmpeg");
      beginShutdown();
      return;
    }
    restoreMainWindow();
  });

  app.whenReady().then(async () => {
    if (process.argv.includes("--quit-for-upgrade")) {
      app.quit();
      return;
    }
    try {
      // 先按偏好把开机自启注册项对齐到当前 exe，再构建菜单，菜单勾选态才准。
      autoLaunch().sync();
      buildApplicationMenu();
      createTray();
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
  // before-quit 统一执行带超时的异步优雅关闭。
  if (!shutdownPromise) app.quit();
});

app.on("before-quit", (event) => {
  if (shutdownComplete) return;
  event.preventDefault();
  beginShutdown();
});

app.on("will-quit", () => {
  stopAllSynchronously();
});

process.on("exit", () => {
  stopAllSynchronously();
});

app.on("activate", () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    void createWindow();
  } else {
    restoreMainWindow();
  }
});

// 处理 IPC 通信：所有异步 handler 统一经过主进程 / 主框架 / 本机 URL 三重校验。
function handleTrustedIpc(channel, handler) {
  ipcMain.handle(channel, (event, ...args) => {
    if (!isTrustedIpcEvent(event)) return null;
    return handler(event, ...args);
  });
}

// 同步接口：preload 在页面脚本执行前调用，确保首个 API 请求就拿到端口和 Token。
ipcMain.on("get-backend-port-sync", (event) => {
  event.returnValue = isTrustedIpcEvent(event) ? backendPort : 0;
});

ipcMain.on("get-api-token-sync", (event) => {
  event.returnValue = isTrustedIpcEvent(event) ? backendToken : "";
});

handleTrustedIpc("get-backend-port", () => backendPort);
handleTrustedIpc("get-output-dir", () => path.join(getDataDir(), "output"));
handleTrustedIpc("get-data-dir", () => getDataDir());
handleTrustedIpc("open-local-database-folder", () => openLocalDatabaseFolder());
handleTrustedIpc("open-group-download-folder", (_event, groupId) => openGroupDownloadFolder(groupId));

// 页面里的 navigator.clipboard 在打包环境常因权限策略被拒，复制走主进程的剪贴板。
handleTrustedIpc("copy-text", (_event, text) => {
  const value = typeof text === "string" ? text : String(text ?? "");
  if (!value) return false;
  clipboard.writeText(value);
  return clipboard.readText() === value;
});

handleTrustedIpc("get-auto-launch", () => {
  return autoLaunch().status();
});

handleTrustedIpc("set-auto-launch", (_event, enabled) => {
  if (typeof enabled !== "boolean") return autoLaunch().status();
  const status = autoLaunch().apply(enabled);
  buildApplicationMenu();
  return status;
});

handleTrustedIpc("select-import-file", async () => {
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

handleTrustedIpc("select-directory", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory"],
  });
  return result.canceled ? null : result.filePaths[0];
});
