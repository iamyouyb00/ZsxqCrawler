"use strict";

/**
 * Node 侧测试夹具的统一入口。
 *
 * 为什么不用 `os.tmpdir()`：受限环境（沙箱、企业组策略、部分 CI runner）里
 * `mkdtempSync` 会以 `EPERM(-4048)` 失败，静态门禁在那种机器上根本跑不完。
 * 固定落在仓库内 `.pytest_tmp/node-fixtures`（已 gitignore），任何环境都可写。
 */

const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "..");
// 每个测试进程独立目录：node --test 默认并行跑多个用例文件，共享同一个
// fixture 根时 Windows 上创建/删除 junction 会互相干扰（表现为偶发失败）。
const FIXTURE_ROOT = path.join(ROOT, ".pytest_tmp", "node-fixtures", String(process.pid));

function makeFixtureDir(prefix) {
  fs.mkdirSync(FIXTURE_ROOT, { recursive: true });
  return fs.mkdtempSync(path.join(FIXTURE_ROOT, prefix));
}

module.exports = { FIXTURE_ROOT, makeFixtureDir };
