"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { makeFixtureDir } = require("../fixtures/test-fixtures");

const { createAutoLaunch, isEphemeralExecutable } = require("../../electron/auto-launch");

function makePrefsPath(name) {
  const dir = makeFixtureDir("auto-launch-");
  return path.join(dir, name || "desktop-preferences.json");
}

function createFakeApp({ openAtLogin = false, userData = os.tmpdir() } = {}) {
  const calls = [];
  const state = { openAtLogin };
  return {
    calls,
    getPath: () => userData,
    getLoginItemSettings: () => ({ openAtLogin: state.openAtLogin }),
    setLoginItemSettings: (options) => {
      calls.push(options);
      state.openAtLogin = Boolean(options.openAtLogin);
    },
  };
}

test("isEphemeralExecutable rejects temp/unpack dirs and accepts installed paths", () => {
  const tmp = path.join(os.tmpdir());
  assert.equal(isEphemeralExecutable(path.join(tmp, "zsxq_e2e3", "app.exe")), true);
  assert.equal(isEphemeralExecutable(tmp), true);
  assert.equal(isEphemeralExecutable("C:\\Program Files\\ZsxqCrawler\\app.exe"), false);
  assert.equal(isEphemeralExecutable(""), true);
});

test("temp copy stays usable but carries an ephemeral warning", () => {
  const app = createFakeApp();
  const handle = createAutoLaunch({
    app,
    prefsPath: makePrefsPath(),
    execPath: path.join(os.tmpdir(), "zsxq_e2e3", "知识星球数据采集器.exe"),
  });

  assert.equal(handle.status().supported, true);
  assert.equal(handle.status().reason, "");
  assert.equal(handle.status().warning, "ephemeral");
  assert.equal(handle.apply(true).enabled, true);
  assert.equal(app.calls.length, 1, "临时副本也应能开启，只是给出提示");
  assert.equal(app.calls[0].openAtLogin, true);
});

test("dev mode never touches the system login item", () => {
  const app = createFakeApp();
  const handle = createAutoLaunch({ app, prefsPath: makePrefsPath(), execPath: "C:\\app\\app.exe", isDev: true });
  assert.equal(handle.status().reason, "dev");
  handle.apply(true);
  assert.equal(app.calls.length, 0);
});

test("apply records the preference and reuses it after the exe path changes", () => {
  const prefsPath = makePrefsPath();
  const app = createFakeApp();
  const first = createAutoLaunch({ app, prefsPath, execPath: "C:\\app\\a\\app.exe" });

  assert.deepEqual(first.apply(true).enabled, true);
  assert.equal(app.calls.length, 1);
  assert.equal(app.calls[0].path, "C:\\app\\a\\app.exe");
  assert.equal(JSON.parse(fs.readFileSync(prefsPath, "utf8")).autoLaunch, true);

  // 换了一个目录/版本：注册项里是旧路径，按 exe 匹配就会失配
  const movedApp = createFakeApp({ openAtLogin: false });
  const second = createAutoLaunch({ app: movedApp, prefsPath, execPath: "C:\\app\\b\\app.exe" });
  assert.equal(second.status().enabled, false, "换路径后系统注册项失配");

  const synced = second.sync();
  assert.equal(synced.enabled, true, "启动时按偏好重新对齐到当前 exe");
  assert.equal(movedApp.calls.length, 1);
  assert.equal(movedApp.calls[0].path, "C:\\app\\b\\app.exe");
});

test("sync turns the login item off when the preference is off", () => {
  const prefsPath = makePrefsPath();
  fs.writeFileSync(prefsPath, JSON.stringify({ autoLaunch: false }), "utf8");
  const app = createFakeApp({ openAtLogin: true });
  const handle = createAutoLaunch({ app, prefsPath, execPath: "C:\\app\\app.exe" });

  assert.equal(handle.sync().enabled, false);
  assert.equal(app.calls.length, 1);
  assert.equal(app.calls[0].openAtLogin, false);
});

test("portable builds register the portable exe instead of the temp unpacked copy", () => {
  const app = createFakeApp();
  const portable = "D:\\Tools\\ZsxqCrawler-portable.exe";
  const handle = createAutoLaunch({
    app,
    prefsPath: makePrefsPath(),
    execPath: path.join(os.tmpdir(), "1a2b3c", "知识星球数据采集器.exe"),
    portablePath: portable,
  });

  assert.equal(handle.status().supported, true);
  handle.apply(true);
  assert.equal(app.calls[0].path, portable);
});
