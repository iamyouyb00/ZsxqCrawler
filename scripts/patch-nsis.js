// Patch electron-builder's NSIS templates to remove the "appCannotBeClosed"
// retry dialogs, which fire spuriously (e.g. file-lock during CopyFiles, or
// false "app is running" detection with localized Chinese process names).
// Process/file cleanup is handled by assets/installer.nsh (preInit / customCheckAppRunning).
// Idempotent: safe to run on every build.

const fs = require('fs');
const path = require('path');

const templatesDir = path.join(
  __dirname, '..', 'node_modules', 'app-builder-lib', 'templates', 'nsis', 'include'
);

function patchFile(fileName, transformations) {
  const target = path.join(templatesDir, fileName);
  if (!fs.existsSync(target)) {
    console.error('[patch-nsis] template not found:', target);
    process.exit(1);
  }
  let src = fs.readFileSync(target, 'utf8');
  const MARK = '; ZSXQ_PATCHED_V3';
  if (src.includes(MARK)) {
    console.log('[patch-nsis] already patched:', fileName);
    return;
  }
  // strip old marker(s) so this version can re-patch previously patched files
  src = src.replace(/^; ZSXQ_PATCHED[^\n]*\n?/gm, '');
  let changed = false;
  for (const [pattern, replacement] of transformations) {
    if (pattern.test(src)) {
      src = src.replace(pattern, replacement);
      changed = true;
    }
  }
  src = MARK + '\n' + src;
  fs.writeFileSync(target, src, 'utf8');
  console.log('[patch-nsis] patched:', fileName, '(changed=' + changed + ')');
}

// 1) Disable built-in running-app check entirely.
patchFile('allowOnlyOneInstallerInstance.nsh', [
  [/!macro CHECK_APP_RUNNING[\s\S]*?!macroend/,
    '!macro CHECK_APP_RUNNING\n  ; process check disabled by ZsxqCrawler build patch\n!macroend'],
]);

// 2) extractAppPackage.nsh: remove the appCannotBeClosed retry dialog on
//    CopyFiles failure; flow then falls through to the existing fallback
//    Nsis7z::Extract that force-overwrites files (lines below the dialog).
patchFile('extractAppPackage.nsh', [
  [/^\s*MessageBox MB_RETRYCANCEL\|MB_ICONEXCLAMATION "\$\(appCannotBeClosed\)" \/SD IDRETRY IDCANCEL AbortExtract7za\s*$/m,
    '      ; appCannotBeClosed dialog removed by ZsxqCrawler build patch'],
  // removing the only jump to AbortExtract7za leaves an unused-label warning
  // (fatal under -WX), so drop that label and its Quit too
  [/^\s*AbortExtract7za:\s*\n\s*Quit\s*$/m,
    '      ; AbortExtract7za removed by ZsxqCrawler build patch'],
]);

// 3) installUtil.nsh: old-uninstaller failure -> continue instead of dialog.
patchFile('installUtil.nsh', [
  [/MessageBox MB_RETRYCANCEL\|MB_ICONEXCLAMATION "\$\(appCannotBeClosed\)" \/SD IDCANCEL IDRETRY OneMoreAttempt\s*Return/,
    'Goto OneMoreAttempt'],
]);

console.log('[patch-nsis] done.');
