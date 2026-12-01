"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

const PREFS_FILE_NAME = "desktop-preferences.json";

function normalizePath(value) {
  return path.resolve(String(value || "")).replace(/[\\/]+$/, "").toLowerCase();
}

/**
 * 临时目录里的 exe（E2E 副本、解包目录）不能写进开机启动项：
 * 这类目录下次启动就不存在了，注册项会变成一条指向空路径的死记录。
 */
function isEphemeralExecutable(execPath, tmpDir = os.tmpdir()) {
  if (!execPath) return true;
  const target = normalizePath(execPath);
  const tmp = normalizePath(tmpDir);
  if (target === tmp) return true;
  return target.startsWith(`${tmp}${path.sep}`) || target.startsWith(`${tmp}/`);
}

function readPrefsFile(filePath) {
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function writePrefsFile(filePath, patch) {
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    const next = { ...readPrefsFile(filePath), ...patch };
    fs.writeFileSync(filePath, `${JSON.stringify(next, null, 2)}\n`, "utf8");
    return next;
  } catch (err) {
    console.error("写入桌面偏好失败:", err);
    return null;
  }
}

/**
 * 「开机自启」的唯一入口：系统注册项 + 本地偏好文件。
 *
 * 系统注册项是按 exe 路径匹配的，复制一份、换安装目录、更新版本之后，
 * getLoginItemSettings() 就会和注册项失配（界面显示未勾选，开机也不会启动）。
 * 所以这里把用户意图存进偏好文件，每次启动用偏好把注册项重新对齐到当前 exe。
 */
function createAutoLaunch({
  app,
  prefsPath,
  execPath = process.execPath,
  isDev = false,
  platform = process.platform,
  tmpDir = os.tmpdir(),
  portablePath = process.env.PORTABLE_EXECUTABLE_FILE,
}) {
  const portable = Boolean(portablePath);
  const launchPath = portable ? portablePath : execPath;
  const platformSupported = platform === "win32" || platform === "darwin";

  let reason = "";
  let warning = "";
  if (!platformSupported) reason = "unsupported";
  else if (isDev) reason = "dev";
  // portable 包每次运行都从临时目录解包，但 PORTABLE_EXECUTABLE_FILE 指向真实 exe，可以注册。
  // 临时目录里的副本仍然允许开启（E2E 安装、解包目录都会走到这里），只是给出提示：
  // 目录被清理后启动项会失效，这一点由界面上的警示文字和启动时的 sync() 兜底。
  else if (!portable && isEphemeralExecutable(launchPath, tmpDir)) warning = "ephemeral";

  const prefsFile = prefsPath || path.join(app.getPath("userData"), PREFS_FILE_NAME);
  const loginOptions = { path: launchPath, args: [] };

  function osEnabled() {
    if (reason) return false;
    try {
      return Boolean(app.getLoginItemSettings(loginOptions).openAtLogin);
    } catch (err) {
      console.error("读取开机自启状态失败:", err);
      return false;
    }
  }

  function status() {
    return { supported: !reason, reason, warning, enabled: osEnabled(), path: launchPath };
  }

  function apply(enabled) {
    if (reason) return status();
    try {
      app.setLoginItemSettings({ openAtLogin: Boolean(enabled), ...loginOptions });
    } catch (err) {
      console.error("写入开机自启失败:", err);
      return status();
    }
    writePrefsFile(prefsFile, { autoLaunch: Boolean(enabled) });
    return status();
  }

  function sync() {
    if (reason) return status();
    const pref = readPrefsFile(prefsFile).autoLaunch;
    if (typeof pref !== "boolean") return status();
    if (pref === osEnabled()) return status();
    // 注册项与偏好不一致（多半是 exe 换了路径）：按偏好重写到当前 exe。
    return apply(pref);
  }

  return { status, apply, sync, prefsFile, launchPath, reason, warning };
}

module.exports = {
  PREFS_FILE_NAME,
  createAutoLaunch,
  isEphemeralExecutable,
  readPrefsFile,
  writePrefsFile,
};
