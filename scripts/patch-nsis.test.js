"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { patchTemplates } = require("./patch-nsis");

const sourceDir = path.join(__dirname, "..", "node_modules", "app-builder-lib", "templates", "nsis", "include");
const files = ["allowOnlyOneInstallerInstance.nsh", "installUtil.nsh", "extractAppPackage.nsh"];
const quiet = { log() {} };

function fixture(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "zsxq-nsis-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  for (const file of files) {
    let source = fs.readFileSync(path.join(sourceDir, file), "utf8");
    source = source.replace(/^; ZSXQ_PATCHED[^\n]*\n?/gm, "");
    fs.writeFileSync(path.join(directory, file), source);
  }
  return directory;
}

test("safe NSIS patch is idempotent and verification fails closed", (t) => {
  const directory = fixture(t);
  const first = patchTemplates(directory, { logger: quiet });
  const second = patchTemplates(directory, { logger: quiet });
  assert.ok(first.some((item) => item.changed));
  assert.ok(second.every((item) => !item.changed));
  assert.doesNotThrow(() => patchTemplates(directory, { write: false, logger: quiet }));

  const installUtil = path.join(directory, "installUtil.nsh");
  fs.appendFileSync(installUtil, '\nStrCpy $uninstallString "" ; skip old uninstaller (ZsxqCrawler build patch)\n');
  assert.throws(() => patchTemplates(directory, { write: false, logger: quiet }), /verification failed/);
});

test("patched templates retain old uninstaller and remove unsafe extraction fallback", (t) => {
  const directory = fixture(t);
  patchTemplates(directory, { logger: quiet });
  const installUtil = fs.readFileSync(path.join(directory, "installUtil.nsh"), "utf8");
  const extract = fs.readFileSync(path.join(directory, "extractAppPackage.nsh"), "utf8");
  const running = fs.readFileSync(path.join(directory, "allowOnlyOneInstallerInstance.nsh"), "utf8");
  assert.match(installUtil, /ExecWait '\"\$uninstallerFileNameTemp\" \/S \/KEEP_APP_DATA/);
  assert.match(installUtil, /ZsxqAbortUninstall:[\s\S]*SetErrorLevel 2[\s\S]*Quit/);
  assert.match(installUtil, /IfErrors 0 \+3[\s\S]*Not able to launch uninstaller![\s\S]*SetErrorLevel 2[\s\S]*Quit/);
  assert.doesNotMatch(installUtil, /skip old uninstaller|give up on old uninstaller/);
  assert.equal((extract.match(/Nsis7z::Extract/g) || []).length, 1);
  assert.match(extract, /AbortExtract7za:[\s\S]*SetErrorLevel 2[\s\S]*Quit/);
  assert.match(running, /!insertmacro customCheckAppRunning/);
});
