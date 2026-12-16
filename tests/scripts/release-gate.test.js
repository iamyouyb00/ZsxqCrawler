"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { makeFixtureDir } = require("../fixtures/test-fixtures");
const { checkReleaseGate } = require("../../scripts/release-gate");

const root = path.join(__dirname, "..", "..");

// 测试夹具固定落在仓库内：受限 TEMP（沙箱/企业策略）下 mkdtempSync 会被
// EPERM 拒绝，而静态门禁必须在任何环境都能跑。
test("default release gate reports unsigned/ffmpeg limitations without claiming success", () => {
  const result = checkReleaseGate({ platform: "win32", arch: "x64", env: {}, cwd: root });
  assert.ok(result.warnings.some((item) => item.includes("ffmpeg")));
});

test("enabled signing, notarization and ffmpeg gates fail without real inputs", (t) => {
  const temp = makeFixtureDir("release-");
  t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
  assert.throws(
    () => checkReleaseGate({ platform: "win32", env: { ZSXQ_REQUIRE_SIGNING: "1", ZSXQ_REQUIRE_FFMPEG: "1" }, cwd: root }),
    /CSC_LINK|required vendored ffmpeg/
  );
  assert.throws(
    () => checkReleaseGate({ platform: "darwin", env: { ZSXQ_REQUIRE_NOTARIZATION: "1" }, cwd: root }),
    /APPLE_ID|APPLE_APP_SPECIFIC_PASSWORD|APPLE_TEAM_ID/
  );

  const certificate = path.join(temp, "certificate.pfx");
  fs.writeFileSync(certificate, "test-only");
  assert.doesNotThrow(() => checkReleaseGate({
    platform: "win32", env: { ZSXQ_REQUIRE_SIGNING: "1", CSC_LINK: certificate }, cwd: root,
  }));
});
