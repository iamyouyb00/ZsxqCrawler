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
    "    ClearErrors",
    "    Goto ZsxqUninstallDone",
    "  ZsxqAbortUninstall:",
    "    SetErrorLevel 2",
    "    Quit",
    "  ZsxqUninstallDone:",
    "FunctionEnd",
  ].join("\n");
  // Older builds of this patch injected `SetErrors` here. Normalize it away: a stale
  // error flag survives the Goto and makes handleUninstallResult's `IfErrors` abort
  // with `SetErrorLevel 2 / Quit`, so every install whose old uninstaller file is
  // missing (a first install, or a stale registry entry) silently died.
  src = src.replace(
    /(  DoesNotExist:\r?\n[ \t]*)SetErrors([ \t]*\r?\n[ \t]*Goto ZsxqUninstallDone)/g,
    "$1ClearErrors$2"
  );
  if (!src.includes("  ZsxqAbortUninstall:")) {
    // DoesNotExist is the *success* path: ExecWait failed because there is no old
    // uninstaller file to run, which is exactly what a first install looks like.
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
  // `IfErrors 0 +3` counts *lines*, so inserting the fail-closed lines here would make
  // the relative jump land on `Quit` and abort every install. Use a label instead so
  // the success path stays correct no matter how many lines follow.
  const safeLaunchFailure = [
    "  IfErrors 0 ZsxqUninstallLaunched",
    "  DetailPrint `Uninstall was not successful. Not able to launch uninstaller!`",
    "  SetErrorLevel 2",
    "  Quit",
    "",
    "  ZsxqUninstallLaunched:",
  ].join("\n");
  if (src.includes(unsafeLaunchFailure)) {
    src = src.replace(unsafeLaunchFailure, safeLaunchFailure);
  } else if (!src.includes(safeLaunchFailure)) {
    throw new Error("old uninstaller launch failure block not found; review electron-builder upgrade");
  }
  return src;
}

function patchExtraction(src) {
  // Upstream ends up relying on a non-atomic Nsis7z::Extract fallback that ignores
  // copy errors, so that fallback is removed here. The replacement must not rely on
  // Goto/labels inside the macro: those labels live in macro scope, and combining this
  // patch with the uninstall patches made control flow jump into the wrong label and
  // silently abort every install with exit code 2. Plain IntCmp branches keep the
  // abort path explicit without any label hopping.
  const safeBlock = [
    "    # Retry a few times, then abort without falling back to a non-atomic extract.",
    "    IntCmp $R1 5 AbortExtract7za RetryExtract7za RetryExtract7za",
    "",
    "  AbortExtract7za:",
    "    SetErrorLevel 2",
    "    Quit",
    "",
    "  RetryExtract7za:",
    "    Sleep 1000",
    "    Goto LoopExtract7za",
    "",
    "  DoneExtract7za:",
    "!macroend",
  ].join("\n");
  if (!src.includes(safeBlock)) {
    src = replaceRequired(
      src,
      /    DetailPrint `Can't modify[\s\S]*?!macroend/,
      "    DetailPrint `Can't modify \"${PRODUCT_NAME}\"'s files.`\n" + safeBlock,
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
      // No previous installation is a success path. It must ClearErrors, otherwise the
      // stale error flag makes handleUninstallResult abort with exit code 2, and it must
      // hop over the abort label so a fresh install cannot fall into it.
      if (!/DoesNotExist:\s*\r?\n\s*ClearErrors\s*\r?\n\s*Goto ZsxqUninstallDone/.test(out)) {
        throw new Error("DoesNotExist leaves the error flag set; use ClearErrors and jump to ZsxqUninstallDone");
      }
      if (!/IfErrors 0 ZsxqUninstallLaunched[\s\S]*?SetErrorLevel 2[\s\S]*?Quit[\s\S]*?ZsxqUninstallLaunched:/.test(out)) {
        throw new Error("old uninstaller launch failure is not fail-closed");
      }
      if (/IfErrors 0 \+3/.test(out)) {
        throw new Error("relative IfErrors jump reintroduced; inserting lines makes it land on Quit");
      }
    }
    if (fileName === "extractAppPackage.nsh") {
      if ((out.match(/Nsis7z::Extract/g) || []).length !== 1) {
        throw new Error("unsafe fallback extraction is still present");
      }
      if (!out.includes("AbortExtract7za") || !out.includes("SetErrorLevel 2")) {
        throw new Error("extraction failure is not fail-closed");
      }
      // The abort path must be reachable without relying on label jumping across the
      // retry branch, which previously jumped into Abort and aborted every install.
      if (!/IntCmp \$R1 5 AbortExtract7za/.test(out)) {
        throw new Error("extraction abort branch missing; expected an explicit IntCmp to AbortExtract7za");
      }
      if (/Goto AbortExtract7za/.test(out)) {
        throw new Error("label-jumping abort reintroduced; use IntCmp to avoid cross-macro label collisions");
      }
      if (/Goto DoneExtract7za/.test(out)) {
        throw new Error("unstoppable extraction fallback reintroduced; review the template");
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
