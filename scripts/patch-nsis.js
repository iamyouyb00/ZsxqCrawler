// Patch electron-builder's NSIS template to disable its built-in "app is running"
// check (which shows an unreliable appCannotBeClosed dialog for Chinese process
// names). Process cleanup is handled by assets/installer.nsh (preInit / customCheckAppRunning).
// Idempotent: safe to run on every build.

const fs = require('fs');
const path = require('path');

const target = path.join(
  __dirname,
  '..', 'node_modules', 'app-builder-lib', 'templates', 'nsis', 'include',
  'allowOnlyOneInstallerInstance.nsh'
);

if (!fs.existsSync(target)) {
  console.error('[patch-nsis] template not found:', target);
  process.exit(1);
}

let src = fs.readFileSync(target, 'utf8');

const MARKER = '; ZSXQ_PATCHED_CHECK_APP_RUNNING';

if (src.includes(MARKER)) {
  console.log('[patch-nsis] already patched, skip.');
  process.exit(0);
}

// Replace the whole CHECK_APP_RUNNING macro definition with a no-op.
const macroPattern = /!macro CHECK_APP_RUNNING[\s\S]*?!macroend/;
if (!macroPattern.test(src)) {
  console.error('[patch-nsis] CHECK_APP_RUNNING macro not found; template format changed.');
  process.exit(1);
}

src = src.replace(macroPattern, `${MARKER}\n!macro CHECK_APP_RUNNING\n  ; process check disabled by ZsxqCrawler build patch\n!macroend`);

fs.writeFileSync(target, src, 'utf8');
console.log('[patch-nsis] patched:', target);
