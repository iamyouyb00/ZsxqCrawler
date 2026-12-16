"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { makeFixtureDir } = require("../fixtures/test-fixtures");
const { migrateData, STATE_FILE } = require("../../electron/data-migration");

const quiet = { log() {}, warn() {} };

function fixture(t) {
  const root = makeFixtureDir("migrate-");
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const source = path.join(root, "old");
  const target = path.join(root, "new");
  fs.mkdirSync(source);
  return { root, source, target };
}

function write(file, content, mtime) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, content);
  if (mtime) fs.utimesSync(file, mtime, mtime);
}

test("partial target still receives every missing data category", (t) => {
  const { source, target } = fixture(t);
  write(path.join(source, "config.toml"), "old");
  write(path.join(target, "config.toml"), "new");
  for (const name of ["topics", "files", "columns", "account", "settings", "cache", "output"]) {
    write(path.join(source, name, "item.txt"), name);
  }
  const stats = migrateData({ target, sources: [source], logger: quiet });
  assert.equal(stats.copied, 7);
  assert.equal(stats.skipped, 1);
  assert.equal(fs.readFileSync(path.join(target, "config.toml"), "utf8"), "new");
  assert.equal(fs.readFileSync(path.join(target, "topics", "item.txt"), "utf8"), "topics");
  assert.ok(fs.existsSync(path.join(target, STATE_FILE)));
});

test("a source can restrict which data names it contributes", (t) => {
  const { root, source, target } = fixture(t);
  const repoRoot = path.join(root, "repo");
  // 仓库根目录：output 是旧数据，images 是版本库里的文档截图
  write(path.join(repoRoot, "output", "logs", "a.txt"), "log");
  write(path.join(repoRoot, "images", "home.png"), "screenshot");
  write(path.join(repoRoot, "config.toml"), "repo-config");

  const names = ["output", "config.toml"]; // 不含 images
  migrateData({
    target,
    sources: [source, { path: repoRoot, names }],
    logger: quiet,
  });

  assert.equal(fs.readFileSync(path.join(target, "output", "logs", "a.txt"), "utf8"), "log");
  assert.equal(fs.readFileSync(path.join(target, "config.toml"), "utf8"), "repo-config");
  // 仓库截图不应被当成用户数据搬走
  assert.equal(fs.existsSync(path.join(target, "images")), false);
});

test("plain string sources still use the default data names", (t) => {
  const { source, target } = fixture(t);
  write(path.join(source, "images", "cache.png"), "cached");
  migrateData({ target, sources: [source], logger: quiet });
  // 默认名字表包含 images（安装版/绿色版真实图片缓存可能落在数据目录根）
  assert.equal(fs.readFileSync(path.join(target, "images", "cache.png"), "utf8"), "cached");
});

test("all source candidates are processed without deleting the source", (t) => {
  const { root, source, target } = fixture(t);
  const second = path.join(root, "older-user-data");
  write(path.join(source, "topics", "a.txt"), "a");
  write(path.join(second, "columns", "b.txt"), "b");
  migrateData({ target, sources: [source, second, source, target], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, "topics", "a.txt"), "utf8"), "a");
  assert.equal(fs.readFileSync(path.join(target, "columns", "b.txt"), "utf8"), "b");
  assert.ok(fs.existsSync(path.join(source, "topics", "a.txt")));
  assert.ok(fs.existsSync(path.join(second, "columns", "b.txt")));
});

test("ordinary file is backed up only when source is newer and not smaller", (t) => {
  const { source, target } = fixture(t);
  write(path.join(source, "config.toml"), "newer-and-larger", new Date("2026-01-02"));
  write(path.join(target, "config.toml"), "old", new Date("2026-01-01"));
  migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, "config.toml"), "utf8"), "newer-and-larger");
  const backups = fs.readdirSync(path.join(target, ".zsxq-migration-backups", "0"));
  assert.deepEqual(backups, ["config.toml"]);
  assert.equal(fs.readFileSync(path.join(target, ".zsxq-migration-backups", "0", "config.toml"), "utf8"), "old");

  fs.unlinkSync(path.join(source, "config.toml"));
  write(path.join(source, "schedule.toml"), "x", new Date("2026-02-02"));
  write(path.join(target, "schedule.toml"), "much-larger", new Date("2026-01-01"));
  const stats = migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, "schedule.toml"), "utf8"), "much-larger");
  assert.equal(stats.skipped, 1);
});

test("existing SQLite family is never overwritten, even with newer source WAL", (t) => {
  const { source, target } = fixture(t);
  write(path.join(source, "output", "databases", "zsxq_config.db"), "source-db");
  write(path.join(source, "output", "databases", "zsxq_config.db-wal"), "source-wal");
  write(path.join(target, "output", "databases", "zsxq_config.db"), "target-db");
  write(path.join(target, "output", "databases", "zsxq_config.db-wal"), "target-wal");
  const stats = migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, "output", "databases", "zsxq_config.db"), "utf8"), "target-db");
  assert.equal(fs.readFileSync(path.join(target, "output", "databases", "zsxq_config.db-wal"), "utf8"), "target-wal");
  assert.ok(stats.skipped >= 1);
});

test("missing SQLite family copies WAL/journal but not shared-memory", (t) => {
  const { source, target } = fixture(t);
  const relative = path.join("output", "databases", "zsxq_config.db");
  write(path.join(source, relative), "db");
  write(path.join(source, relative + "-wal"), "wal");
  write(path.join(source, relative + "-journal"), "journal");
  write(path.join(source, relative + "-shm"), "shm");
  migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, relative), "utf8"), "db");
  assert.equal(fs.readFileSync(path.join(target, relative + "-wal"), "utf8"), "wal");
  assert.equal(fs.readFileSync(path.join(target, relative + "-journal"), "utf8"), "journal");
  assert.equal(fs.existsSync(path.join(target, relative + "-shm")), false);
});

test("orphan WAL and symbolic links are not migrated", (t) => {
  const { root, source, target } = fixture(t);
  write(path.join(source, "output", "orphan.db-wal"), "orphan");
  const outsideDir = path.join(root, "outside-dir");
  write(path.join(outsideDir, "data.txt"), "outside");
  // A directory junction exercises symlink rejection without Windows admin rights.
  fs.symlinkSync(outsideDir, path.join(source, "cache"), "junction");
  const linkStat = fs.lstatSync(path.join(source, "cache"));
  const linkWasCreated = linkStat.isSymbolicLink();
  migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.existsSync(path.join(target, "output", "orphan.db-wal")), false);
  // 部分受限进程里 Windows 会把 junction 创建请求降级成普通目录（lstat 不是
  // symbolic link），此时没有符号链接可测；只验证孤儿 WAL 断言，避免环境差异
  // 让整个静态门禁失败。正常终端下 linkWasCreated=true，符号链接断言照常执行。
  if (linkWasCreated) {
    assert.equal(fs.existsSync(path.join(target, "cache")), false);
  }
  assert.equal(fs.existsSync(path.join(outsideDir, "data.txt")), true);
});

test("interrupted SQLite family migration resumes without accepting a partial database", (t) => {
  const { source, target } = fixture(t);
  const relative = path.join("output", "databases", "zsxq_config.db");
  write(path.join(source, relative), "complete-db");
  write(path.join(source, relative + "-wal"), "complete-wal");

  const interruptedFs = Object.create(fs);
  const originalCopy = fs.copyFileSync.bind(fs);
  let failBaseCopy = true;
  interruptedFs.copyFileSync = (from, to, ...args) => {
    if (failBaseCopy && from === path.join(source, relative)) {
      failBaseCopy = false;
      const error = new Error("simulated interruption before main database commit");
      error.code = "EIO";
      throw error;
    }
    return originalCopy(from, to, ...args);
  };

  assert.throws(
    () => migrateData({ target, sources: [source], fsImpl: interruptedFs, logger: quiet }),
    /simulated interruption/
  );
  assert.equal(fs.existsSync(path.join(target, relative)), false);
  assert.equal(fs.readFileSync(path.join(target, relative + "-wal"), "utf8"), "complete-wal");

  migrateData({ target, sources: [source], logger: quiet });
  assert.equal(fs.readFileSync(path.join(target, relative), "utf8"), "complete-db");
  assert.equal(fs.readFileSync(path.join(target, relative + "-wal"), "utf8"), "complete-wal");
  const state = JSON.parse(fs.readFileSync(path.join(target, STATE_FILE), "utf8"));
  assert.equal(state.pendingDatabase, undefined);
});
