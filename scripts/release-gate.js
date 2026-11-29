"use strict";

const fs = require("fs");
const path = require("path");

const root = path.join(__dirname, "..");
const args = process.argv.slice(2);
const option = (name, fallback) => {
  const index = args.indexOf(name);
  return index >= 0 ? args[index + 1] : fallback;
};
const platform = option("--platform", process.platform);
const arch = option("--arch", process.arch);
const requireValue = (name, env, label = name) => {
  const value = (env[name] || "").trim();
  if (!value) throw new Error(`${label} is required by the enabled release gate`);
  return value;
};
const requireFile = (name, env) => {
  const file = requireValue(name, env);
  if (!fs.existsSync(file) || !fs.statSync(file).isFile()) throw new Error(`${name} does not point to a file: ${file}`);
};

function checkReleaseGate({ platform: targetPlatform, arch: targetArch, env = process.env, cwd = root } = {}) {
  const errors = [];
  const warnings = [];
  const nodeVersion = process.versions.node.split(".").map(Number);
  if (nodeVersion[0] < 22 || (nodeVersion[0] === 22 && nodeVersion[1] < 12)) {
    errors.push(`Node >=22.12.0 is required; current ${process.versions.node}`);
  }
  const pkg = JSON.parse(fs.readFileSync(path.join(cwd, "package.json"), "utf8"));
  const lock = JSON.parse(fs.readFileSync(path.join(cwd, "package-lock.json"), "utf8"));
  for (const name of ["electron", "electron-builder"]) {
    if (!/^\d+\.\d+\.\d+$/.test(pkg.devDependencies[name] || "")) errors.push(`${name} must be pinned exactly`);
    if (lock.packages?.[""]?.devDependencies?.[name] !== pkg.devDependencies[name]) {
      errors.push(`${name} package-lock root entry is inconsistent`);
    }
  }

  const osName = targetPlatform === "win32" ? "win" : targetPlatform === "darwin" ? "mac" : "linux";
  const executable = targetPlatform === "win32" ? "ffmpeg.exe" : "ffmpeg";
  const ffmpegDir = path.join(cwd, "assets", "vendor", "ffmpeg", `${osName}-${targetArch}`);
  const ffmpeg = path.join(ffmpegDir, executable);
  const ffmpegLicense = path.join(ffmpegDir, "FFMPEG-LICENSE.txt");
  if (env.ZSXQ_REQUIRE_FFMPEG === "1") {
    if (!fs.existsSync(ffmpeg)) errors.push(`required vendored ffmpeg missing: ${ffmpeg}`);
    if (!fs.existsSync(ffmpegLicense)) errors.push(`required ffmpeg license missing: ${ffmpegLicense}`);
  } else {
    warnings.push("ffmpeg is not gate-required; video download needs PATH ffmpeg or ZSXQ_FFMPEG_PATH vendoring");
  }

  if (targetPlatform === "win32" && env.ZSXQ_REQUIRE_SIGNING === "1") {
    try { requireFile("CSC_LINK", env); } catch (error) { errors.push(error.message); }
    warnings.push("Windows Authenticode is checked only as a configured prerequisite; electron-builder must sign successfully");
  }
  if (targetPlatform === "darwin") {
    if (env.ZSXQ_REQUIRE_SIGNING === "1") {
      try { requireFile("CSC_LINK", env); } catch (error) { errors.push(error.message); }
    }
    if (env.ZSXQ_REQUIRE_NOTARIZATION === "1") {
      for (const name of ["APPLE_ID", "APPLE_APP_SPECIFIC_PASSWORD", "APPLE_TEAM_ID"]) {
        try { requireValue(name, env); } catch (error) { errors.push(error.message); }
      }
      warnings.push("Apple notarization requires a macOS runner and successful notarytool submission");
    }
  }
  if (errors.length) throw new Error(`release gate failed:\n- ${errors.join("\n- ")}`);
  return { warnings, platform: targetPlatform, arch: targetArch };
}

if (require.main === module) {
  const result = checkReleaseGate({ platform: option("--platform", process.platform), arch: option("--arch", process.arch) });
  for (const warning of result.warnings) console.warn(`[release-gate] WARN ${warning}`);
  console.log(`[release-gate] prerequisites passed for ${result.platform}/${result.arch}; this does not replace signing/notarization evidence.`);
}

module.exports = { checkReleaseGate };
