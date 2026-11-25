// Patch electron-builder's NSIS templates to remove the "appCannotBeClosed"
// retry dialogs, which fire spuriously during upgrade installs.
//  - allowOnlyOneInstallerInstance.nsh: disable the running-app check entirely
//  - extractAppPackage.nsh: on CopyFiles failure skip the dialog and let the
//    existing Nsis7z::Extract fallback force-overwrite files
//  - installUtil.nsh: after 5 failed attempts at the old uninstaller, RETURN
//    (give up on it and continue installing) instead of showing a dialog.
//    IMPORTANT: must Return, not Goto OneMoreAttempt, otherwise it loops forever.
//
// Idempotent and self-healing: normalizes target blocks to a fixed state, so
// it works regardless of what a previous version of this patch left behind.

const fs = require('fs');
const path = require('path');

const templatesDir = path.join(
  __dirname, '..', 'node_modules', 'app-builder-lib', 'templates', 'nsis', 'include'
);
const MARK = '; ZSXQ_PATCHED_V5';

function readTarget(fileName) {
  const target = path.join(templatesDir, fileName);
  if (!fs.existsSync(target)) {
    console.error('[patch-nsis] template not found:', target);
    process.exit(1);
  }
  let src = fs.readFileSync(target, 'utf8');
  src = src.replace(/^; ZSXQ_PATCHED[^\n]*\n?/gm, '');
  return { target, src };
}

function writeTarget(target, src, fileName) {
  fs.writeFileSync(target, MARK + '\n' + src, 'utf8');
  console.log('[patch-nsis] patched:', fileName);
}

// 1) allowOnlyOneInstallerInstance.nsh: CHECK_APP_RUNNING -> no-op
{
  const { target, src } = readTarget('allowOnlyOneInstallerInstance.nsh');
  const normalized = src.replace(
    /!macro CHECK_APP_RUNNING[\s\S]*?!macroend/,
    '!macro CHECK_APP_RUNNING\n  ; process check disabled by ZsxqCrawler build patch\n!macroend'
  );
  writeTarget(target, normalized, 'allowOnlyOneInstallerInstance.nsh');
}

// 2) extractAppPackage.nsh: remove dialog line and the now-unused abort label
{
  const { target, src } = readTarget('extractAppPackage.nsh');
  let out = src.replace(
    /^\s*MessageBox MB_RETRYCANCEL\|MB_ICONEXCLAMATION "\$\(appCannotBeClosed\)" \/SD IDRETRY IDCANCEL AbortExtract7za\s*$/m,
    '      ; appCannotBeClosed dialog removed by ZsxqCrawler build patch'
  );
  out = out.replace(
    /^\s*AbortExtract7za:\s*\n\s*Quit\s*$/m,
    '      ; AbortExtract7za removed by ZsxqCrawler build patch'
  );
  writeTarget(target, out, 'extractAppPackage.nsh');
}

// 3) installUtil.nsh: normalize the retry-limit block so that >5 attempts
//    returns from the function (continue install) with no dialog and no loop.
//    NOTE: the match starts at "${if}" and does NOT consume the leading
//    whitespace, so the replacement must reuse the captured indent. Otherwise
//    every run prepends another 4 spaces and the patch is not idempotent.
{
  const { target, src } = readTarget('installUtil.nsh');
  let out = src.replace(
    /([ \t]*)\$\{if\} \$R5 > 5[\s\S]*?\$\{endIf\}/,
    (_match, indent) =>
      indent + '${if} $R5 > 5\n' +
      indent + '  Return ; give up on old uninstaller, continue installing\n' +
      indent + '${endIf}'
  );
  // Return path means nothing jumps to OneMoreAttempt anymore; remove the
  // label to avoid "label not used" warning (fatal under -WX). Flow falls
  // through naturally from UninstallLoop into the ExecWait below it.
  out = out.replace(/^\s*OneMoreAttempt:\s*$/m, '      ; OneMoreAttempt label removed by ZsxqCrawler build patch');
  writeTarget(target, out, 'installUtil.nsh');
}

// 4) installUtil.nsh uninstallOldVersion: skip running the OLD uninstaller.
//    Reason: on upgrade the installer extracts and executes the previously
//    installed uninstaller binary, which is built from an older template and
//    still contains the buggy "app cannot be closed" process check that
//    misfires on Chinese process names (dialog appears even with no process).
//    We force $uninstallString to empty right after reading it, so the
//    function takes its own designed "no old version" early-return path.
//    The new installer overwrites files + reinstalls registry/shortcuts.
{
  const { target, src } = readTarget('installUtil.nsh');
  const marker = '; skip old uninstaller (ZsxqCrawler build patch)';
  if (!src.includes(marker)) {
    const out = src.replace(
      /(!insertmacro readReg \$uninstallString "\$rootKey" "\$\{UNINSTALL_REGISTRY_KEY(?:_2)?\}" UninstallString)/g,
      `$1\n  StrCpy $uninstallString "" ${marker}`
    );
    writeTarget(target, out, 'installUtil.nsh (skip old uninstaller)');
  } else {
    writeTarget(target, src, 'installUtil.nsh (skip old uninstaller, already applied)');
  }
}

console.log('[patch-nsis] done.');
