"use strict";

// Optionally stage a user-supplied, verified ffmpeg build. No binary is fetched.
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");

const root = path.join(__dirname, "..");
const platform = process.platform === "win32" ? "win" : process.platform === "darwin" ? "mac" : "linux";
const targetDir = path.join(root, "assets", "vendor", "ffmpeg", `${platform}-${process.arch}`);
const executableName = process.platform === "win32" ? "ffmpeg.exe" : "ffmpeg";
const source = (process.env.ZSXQ_FFMPEG_PATH || "").trim();
const license = (process.env.ZSXQ_FFMPEG_LICENSE_PATH || "").trim();
const required = process.env.ZSXQ_REQUIRE_FFMPEG === "1" || process.env.ZSXQ_VENDOR_FFMPEG === "1";

if (!source) {
  if (required) throw new Error("ZSXQ_REQUIRE_FFMPEG=1 requires ZSXQ_FFMPEG_PATH and ZSXQ_FFMPEG_LICENSE_PATH");
  console.log("[prepare-ffmpeg] not vendored; packaged backend will use ffmpeg from PATH (video download may be unavailable)");
  process.exit(0);
}
if (!license) throw new Error("ZSXQ_FFMPEG_LICENSE_PATH is required when vendoring ffmpeg");
for (const file of [source, license]) {
  if (!fs.existsSync(file) || !fs.statSync(file).isFile()) throw new Error(`ffmpeg input not found: ${file}`);
}
const version = spawnSync(source, ["-version"], { encoding: "utf8", timeout: 10_000, windowsHide: true });
if (version.error || version.status !== 0) {
  throw new Error(`ffmpeg -version failed: ${version.error?.message || version.stderr || version.status}`);
}
const hash = (file) => crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
const files = [
  [source, path.join(targetDir, executableName)],
  [license, path.join(targetDir, "FFMPEG-LICENSE.txt")],
];
fs.mkdirSync(targetDir, { recursive: true });
for (const [from, to] of files) {
  if (fs.existsSync(to) && hash(from) === hash(to)) continue;
  const temp = `${to}.${process.pid}.tmp`;
  fs.copyFileSync(from, temp, fs.constants.COPYFILE_EXCL);
  fs.rmSync(to, { force: true });
  fs.renameSync(temp, to);
  console.log(`[prepare-ffmpeg] staged ${path.basename(to)} sha256=${hash(to)}`);
}
console.log(`[prepare-ffmpeg] ${version.stdout.split(/\r?\n/)[0]}`);
console.log("[prepare-ffmpeg] Electron prepends this directory to the backend PATH; no backend change is required.");
