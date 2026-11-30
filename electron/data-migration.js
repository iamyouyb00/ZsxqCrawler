"use strict";

const fs = require("fs");
const path = require("path");

const STATE_FILE = ".zsxq-migration-state.json";
const BACKUP_DIR = ".zsxq-migration-backups";
const DATA_NAMES = [
  "output", "topics", "files", "columns", "account", "accounts", "settings",
  "cache", "downloads", "images", "config.toml", "schedule.toml", "accounts.json",
  "licenses.db", "schedule_runs.json",
];

function isSqlitePath(filePath) {
  const lower = filePath.toLowerCase();
  return lower.endsWith(".db") || lower.endsWith(".sqlite") || lower.endsWith(".sqlite3")
    || /\.db-(?:wal|journal)$/i.test(lower) || /\.sqlite3?-(?:wal|journal)$/i.test(lower);
}

function databaseBase(filePath) {
  return filePath.replace(/-(?:wal|shm|journal)$/i, "");
}

function exists(filePath, fsImpl) {
  try {
    fsImpl.lstatSync(filePath);
    return true;
  } catch (error) {
    if (error.code === "ENOENT") return false;
    throw error;
  }
}

function assertInside(root, candidate) {
  const relative = path.relative(root, candidate);
  if (relative === "" || (!relative.startsWith(".." + path.sep) && relative !== ".." && !path.isAbsolute(relative))) {
    return;
  }
  throw new Error(`迁移路径越界: ${candidate}`);
}

/**
 * Migrate each known data item independently. Existing SQLite families are never
 * overwritten: choosing a winner without opening/checkpointing both databases can
 * silently lose committed WAL data. Ordinary files are replaced only when the
 * source is strictly newer and at least as large, after backing up the target.
 *
 * `sources` entries are either a directory path (uses the shared `names`) or
 * `{ path, names }` to override the item list for that source only — the repo
 * root points at a checkout, where e.g. `images/` holds documentation screenshots
 * rather than user data.
 */
function migrateData({
  target,
  sources,
  names = DATA_NAMES,
  fsImpl = fs,
  logger = console,
  now = Date.now,
}) {
  const targetRoot = path.resolve(target);
  const stats = { copied: 0, replaced: 0, skipped: 0, backups: 0, errors: 0 };
  let sequence = 0;
  fsImpl.mkdirSync(targetRoot, { recursive: true });

  const statePath = path.join(targetRoot, STATE_FILE);
  let state = { version: 1, sources: {} };
  if (exists(statePath, fsImpl)) {
    try {
      state = JSON.parse(fsImpl.readFileSync(statePath, "utf8"));
    } catch (error) {
      logger.warn(`迁移状态文件损坏，将按逐项规则重新检查: ${error.message}`);
    }
  }

  const persistState = () => {
    const temp = `${statePath}.${process.pid}.${now()}.tmp`;
    fsImpl.writeFileSync(temp, JSON.stringify(state, null, 2), "utf8");
    try {
      fsImpl.renameSync(temp, statePath);
    } catch (error) {
      try { fsImpl.unlinkSync(statePath); } catch (_) { /* state is advisory */ }
      fsImpl.renameSync(temp, statePath);
    }
  };

  const skip = (source, reason) => {
    stats.skipped += 1;
    logger.log(`保留现有数据: ${source} (${reason})`);
  };

  const atomicCopy = (source, destination, replace = false, strict = false) => {
    assertInside(targetRoot, destination);
    fsImpl.mkdirSync(path.dirname(destination), { recursive: true });
    const temp = path.join(
      path.dirname(destination),
      `.${path.basename(destination)}.zsxq-migrate-${process.pid}-${now()}-${sequence++}.tmp`
    );
    try {
      fsImpl.copyFileSync(source, temp, fsImpl.constants.COPYFILE_EXCL);
      // A verified backup must exist before replacing an ordinary target file.
      if (replace) fsImpl.rmSync(destination, { force: true });
      fsImpl.renameSync(temp, destination);
      stats.copied += 1;
    } catch (error) {
      try { fsImpl.unlinkSync(temp); } catch (_) { /* already absent */ }
      if (!strict && (error.code === "EEXIST" || error.code === "EPERM" || error.code === "EACCES")) {
        skip(destination, "迁移期间目标已被占用或已存在");
        return false;
      }
      throw error;
    }
    return true;
  };

  const migrateDatabaseFamily = (source, destination, sourceKey, relativePath) => {
    const base = databaseBase(source);
    const destinationBase = databaseBase(destination);
    const pending = state.pendingDatabase;
    if (pending && (pending.destination || pending.relativePath) === relativePath) {
      if (exists(destinationBase, fsImpl)) {
        // The main database is the commit marker: sidecars are installed first.
        delete state.pendingDatabase;
        persistState();
      } else {
        // Recover only sidecars that match the interrupted attempt's recorded size.
        for (const item of pending.files || []) {
          if (!item || typeof item.name !== "string" || item.name === path.basename(base)) continue;
          const partial = path.join(path.dirname(destinationBase), item.name);
          if (!exists(partial, fsImpl)) continue;
          const partialStat = fsImpl.lstatSync(partial);
          if (!partialStat.isFile() || partialStat.isSymbolicLink() || partialStat.size !== item.size) {
            throw new Error(`SQLite 中断迁移残留与记录不一致，拒绝自动删除: ${partial}`);
          }
          fsImpl.rmSync(partial, { force: true });
        }
      }
    }

    const family = [base];
    for (const suffix of ["-wal", "-journal"]) {
      if (exists(base + suffix, fsImpl)) family.push(base + suffix);
    }
    if (family.some((file) => exists(destinationBase + file.slice(base.length), fsImpl))) {
      skip(destination, "目标已存在 SQLite 主库/WAL/日志，禁止自动覆盖或合并");
      return;
    }

    state.pendingDatabase = {
      sourceKey,
      relativePath,
      destination: relativePath,
      files: family.map((file) => ({ name: path.basename(file), size: fsImpl.lstatSync(file).size })),
    };
    persistState();
    // Install WAL/journal first and the main database last. A crash can therefore
    // never leave a main database that silently omits its committed sidecar data.
    const ordered = [...family.filter((file) => file !== base), base];
    for (const file of ordered) {
      const targetFile = destinationBase + file.slice(base.length);
      atomicCopy(file, targetFile, false, true);
    }
    delete state.pendingDatabase;
    persistState();
    logger.log(`迁移 SQLite 完整文件组: ${base} (含 ${family.length - 1} 个 WAL/日志文件)`);
  };

  const migratePath = (source, destination, sourceKey, relativePath) => {
    assertInside(targetRoot, destination);
    const sourceStat = fsImpl.lstatSync(source);
    if (sourceStat.isSymbolicLink()) {
      skip(source, "符号链接不迁移，避免越界读取");
      return;
    }
    if (path.basename(source) === STATE_FILE || source.endsWith("-shm")) return;

    if (sourceStat.isDirectory()) {
      if (exists(destination, fsImpl) && !fsImpl.lstatSync(destination).isDirectory()) {
        skip(source, "目标是文件，无法合并目录");
        return;
      }
      fsImpl.mkdirSync(destination, { recursive: true });
      for (const entry of fsImpl.readdirSync(source).sort()) {
        if (entry === BACKUP_DIR || entry.startsWith(".zsxq-migrate-")) continue;
        migratePath(
          path.join(source, entry), path.join(destination, entry), sourceKey,
          path.posix.join(relativePath.split(path.sep).join("/"), entry)
        );
      }
      return;
    }
    if (!sourceStat.isFile()) {
      skip(source, "非常规文件不迁移");
      return;
    }

    if (isSqlitePath(source)) {
      if (!/\.(?:db|sqlite|sqlite3)$/i.test(source)) {
        skip(source, "孤立 WAL/日志不迁移");
      } else {
        migrateDatabaseFamily(source, destination, sourceKey, relativePath);
      }
      return;
    }

    if (!exists(destination, fsImpl)) {
      atomicCopy(source, destination);
      logger.log(`迁移缺失数据: ${source} -> ${destination}`);
      return;
    }
    const targetStat = fsImpl.lstatSync(destination);
    if (!targetStat.isFile()) {
      skip(source, "目标不是常规文件");
      return;
    }
    if (sourceStat.mtimeMs <= targetStat.mtimeMs || sourceStat.size < targetStat.size) {
      skip(source, "目标更新或更大；mtime/大小规则要求保留目标");
      return;
    }

    const backup = path.join(targetRoot, BACKUP_DIR, sourceKey, relativePath);
    assertInside(targetRoot, backup);
    fsImpl.mkdirSync(path.dirname(backup), { recursive: true });
    if (!exists(backup, fsImpl)) {
      fsImpl.copyFileSync(destination, backup, fsImpl.constants.COPYFILE_EXCL);
      stats.backups += 1;
    }
    if (atomicCopy(source, destination, true)) {
      stats.replaced += 1;
      logger.log(`源文件更新且更大，已备份后迁移: ${source}; 备份: ${backup}`);
    }
  };

  const uniqueSources = [];
  for (const entry of sources) {
    const source = typeof entry === "string" ? entry : entry && entry.path;
    const resolved = path.resolve(source || "");
    if (!source || resolved === targetRoot || uniqueSources.includes(resolved)) continue;
    if (!exists(resolved, fsImpl) || !fsImpl.lstatSync(resolved).isDirectory()) continue;
    uniqueSources.push({
      path: resolved,
      names: typeof entry === "string" || !entry.names ? names : entry.names,
    });
  }

  try {
    for (let index = 0; index < uniqueSources.length; index += 1) {
      const { path: source, names: sourceNames } = uniqueSources[index];
      const sourceKey = String(index);
      for (const name of sourceNames) {
        const sourcePath = path.join(source, name);
        if (!exists(sourcePath, fsImpl)) continue;
        migratePath(sourcePath, path.join(targetRoot, name), sourceKey, name);
        persistState();
      }
      state.sources[sourceKey] = { path: source, completedAt: new Date(now()).toISOString() };
      persistState();
    }
  } catch (error) {
    stats.errors += 1;
    try { persistState(); } catch (_) { /* preserve original error */ }
    throw new Error(`历史数据迁移中断，旧目录未删除；修复后可重试: ${error.message}`);
  }
  return stats;
}

module.exports = { DATA_NAMES, STATE_FILE, migrateData, isSqlitePath };
