"use strict";

// Minimal, fail-closed patches for electron-builder 26's NSIS templates.
// The unsafe V6 patch (skip old uninstaller, ignore copy errors) is normalized
// away. Upgrade order is enforced by assets/installer.nsh and the stock
// installSection: app/backend exit -> old uninstaller succeeds -> new files.

const fs = require("fs");
const path = require("path");

const MARK = "; ZSXQ_PATCHED_V7_UPGRADE_SAFETY";
const templatesDir = path.join(
  __dirname, "..", "node_modules", "app-builder-lib", "templates", "nsis", "include"
);

function readTarget(directory, fileName) {
  const target = path.join(directory, fileName);
  if (!fs.existsSync(target)) throw new Error(`template not found: ${target}`);
  let src = fs.readFileSync(target, "utf8");
  src = src.replace(/^; ZSXQ_PATCHED[^\n]*\n?/gm, "");
  // Normalize the two known V6 regressions before applying the safe patch.
  src = src.replace(
    /^[ \t]*StrCpy \$uninstallString "" ; skip old uninstaller \(ZsxqCrawler build patch\)[ \t]*\r?\n/gm,
    ""
  );
  return { target, src };
}

function replaceRequired(src, pattern, replacement, label) {
  pattern.lastIndex = 0;
  if (!pattern.test(src)) throw new Error(`source pattern not found (${label})`);
  pattern.lastIndex = 0;
  return src.replace(pattern, replacement);
}

function patchUninstallRetry(src) {
  const retryBlock = [
    "    ${if} $R5 > 5",
    '      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY OneMoreAttempt IDCANCEL ZsxqAbortUninstall',
    "    ${endif}",
  ].join("\n");
  if (!src.includes(retryBlock)) {
    src = replaceRequired(
      src,
      /([ \t]*)\$\{if\} \$R5 > 5[\s\S]*?\$\{endIf\}/,
      () => retryBlock,
      "uninstall retry limit"
    );
  }
  src = src.replace(
    /^[ \t]*; OneMoreAttempt label removed by ZsxqCrawler build patch[ \t]*$/gm,
    "    OneMoreAttempt:"
  );
  if (!/^[ \t]*OneMoreAttempt:[ \t]*\r?$/m.test(src)) {
    throw new Error("uninstall retry label is missing; review electron-builder upgrade");
  }
  const abortBlock = [
    "  DoesNotExist:",
    "    SetErrors",
    "  ZsxqAbortUninstall:",
    "    SetErrorLevel 2",
    "    Quit",
    "FunctionEnd",
  ].join("\n");
  if (!src.includes("  ZsxqAbortUninstall:")) {
    src = replaceRequired(
      src,
      /  DoesNotExist:\s*\r?\n\s*SetErrors\s*\r?\nFunctionEnd/,
      abortBlock,
      "uninstall hard failure"
    );
  }
  const unsafeLaunchFailure = [
    "  IfErrors 0 +3",
    "  DetailPrint `Uninstall was not successful. Not able to launch uninstaller!`",
    "  Return",
  ].join("\n");
  const safeLaunchFailure = [
    "  IfErrors 0 +3",
    "  DetailPrint `Uninstall was not successful. Not able to launch uninstaller!`",
    "  SetErrorLevel 2",
    "  Quit",
  ].join("\n");
  if (src.includes(unsafeLaunchFailure)) {
    src = src.replace(unsafeLaunchFailure, safeLaunchFailure);
  } else if (!src.includes(safeLaunchFailure)) {
    throw new Error("old uninstaller launch failure block not found; review electron-builder upgrade");
  }
  return src;
}

function patchExtraction(src) {
  const safeBlock = [
    "    ${if} $R1 < 5",
    "      # Try copying a few times before asking for a user action.",
    "      Goto RetryExtract7za",
    "    ${else}",
    '      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDRETRY IDRETRY RetryExtract7za IDCANCEL AbortExtract7za',
    "    ${endif}",
    "",
    "  AbortExtract7za:",
    "    SetErrorLevel 2",
    "    Quit",
  ].join("\n");
  if (!src.includes(safeBlock)) {
    src = replaceRequired(
      src,
      /    \$\{if\} \$R1 < 5[\s\S]*?^[ \t]*AbortExtract7za:[ \t]*\r?\n[ \t]*Quit/m,
      safeBlock,
      "extract hard failure"
    );
  }
  return src;
}

function patchTemplates(directory, { write = true, logger = console } = {}) {
  const results = [];
  for (const fileName of ["allowOnlyOneInstallerInstance.nsh", "installUtil.nsh", "extractAppPackage.nsh"]) {
    const { target, src } = readTarget(directory, fileName);
    let out = src;
    if (fileName === "allowOnlyOneInstallerInstance.nsh") {
      const macro = /!macro CHECK_APP_RUNNING[\s\S]*?!macroend/.exec(out)?.[0] || "";
      if (!macro.includes("!insertmacro customCheckAppRunning")) {
        throw new Error("CHECK_APP_RUNNING no longer invokes customCheckAppRunning; review electron-builder upgrade");
      }
      if (macro.includes("process check disabled")) {
        throw new Error("unsafe disabled process-check template detected; reinstall dependencies with npm ci");
      }
    } else if (fileName === "installUtil.nsh") {
      out = patchUninstallRetry(out);
    } else {
      out = patchExtraction(out);
    }

    if (fileName === "installUtil.nsh") {
      const reads = (out.match(/!insertmacro readReg \$uninstallString/g) || []).length;
      if (reads !== 2) throw new Error(`expected 2 old-uninstaller registry reads, found ${reads}`);
      if (out.includes("skip old uninstaller") || out.includes("give up on old uninstaller")) {
        throw new Error("old uninstaller bypass is still present");
      }
      if (!out.includes('ExecWait \'"$uninstallerFileNameTemp" /S /KEEP_APP_DATA')) {
        throw new Error("old uninstaller execution guard is missing");
      }
      if (!out.includes("ZsxqAbortUninstall") || !out.includes("SetErrorLevel 2")) {
        throw new Error("uninstall failure is not fail-closed");
      }
      if (!/IfErrors 0 \+3[\s\S]*?Not able to launch uninstaller![\s\S]*?SetErrorLevel 2[\s\S]*?Quit/.test(out)) {
        throw new Error("old uninstaller launch failure is not fail-closed");
      }
    }
    if (fileName === "extractAppPackage.nsh") {
      if ((out.match(/Nsis7z::Extract/g) || []).length !== 1) {
        throw new Error("unsafe fallback extraction is still present");
      }
      if (!out.includes("AbortExtract7za") || !out.includes("SetErrorLevel 2")) {
        throw new Error("extraction failure is not fail-closed");
      }
    }

    const current = fs.readFileSync(target, "utf8");
    const desired = `${MARK}\n${out}`;
    if (!write && desired !== current) {
      throw new Error(`template verification failed (${fileName}); run npm ci and scripts/patch-nsis.js`);
    }
    if (write && desired !== current) {
      fs.writeFileSync(target, desired, "utf8");
      logger.log("[patch-nsis] patched:", fileName);
    } else {
      logger.log("[patch-nsis] verified:", fileName);
    }
    results.push({ fileName, changed: desired !== current });
  }
  return results;
}

if (require.main === module) {
  const write = !process.argv.includes("--check");
  patchTemplates(templatesDir, { write });
  console.log(write ? "[patch-nsis] safe upgrade patch applied." : "[patch-nsis] verification passed.");
}

module.exports = { MARK, patchTemplates, readTarget };
