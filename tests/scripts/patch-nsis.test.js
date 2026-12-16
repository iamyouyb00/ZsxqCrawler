"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { makeFixtureDir } = require("../fixtures/test-fixtures");
const { patchTemplates } = require("../../scripts/patch-nsis");

// 用例上移两级到 tests/scripts/，模板与安装器宏仍在仓库根下的 node_modules / assets
const sourceDir = path.join(__dirname, "..", "..", "node_modules", "app-builder-lib", "templates", "nsis", "include");
const files = ["allowOnlyOneInstallerInstance.nsh", "installUtil.nsh", "extractAppPackage.nsh"];
const quiet = { log() {} };

function fixture(t) {
  const directory = makeFixtureDir("nsis-");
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
  // The launch-failure guard must use a label, not `IfErrors 0 +3`: a relative jump
  // counts lines, so inserting the fail-closed lines makes it land on `Quit` and
  // abort every install.
  assert.match(installUtil, /IfErrors 0 ZsxqUninstallLaunched[\s\S]*Not able to launch uninstaller![\s\S]*SetErrorLevel 2[\s\S]*Quit[\s\S]*ZsxqUninstallLaunched:/);
  assert.doesNotMatch(installUtil, /IfErrors 0 \+3/);
  // DoesNotExist means no old uninstaller file to run (a first install). It must clear
  // the error flag, or handleUninstallResult's IfErrors takes the abort path and the
  // installer exits with code 2 before writing anything.
  assert.match(installUtil, /DoesNotExist:\s*\n\s*ClearErrors\s*\n\s*Goto ZsxqUninstallDone/);
  assert.doesNotMatch(installUtil, /DoesNotExist:\s*\n\s*SetErrors/);
  assert.doesNotMatch(installUtil, /skip old uninstaller|give up on old uninstaller/);
  assert.equal((extract.match(/Nsis7z::Extract/g) || []).length, 1);
  assert.match(extract, /AbortExtract7za:[\s\S]*SetErrorLevel 2[\s\S]*Quit/);
  assert.match(running, /!insertmacro customCheckAppRunning/);
});

// assets/installer.nsh is our own macro, not a patched template, and it is where the
// silent "installer window flashes and closes" bug lived. Keep a source-level guard.
test("customCheckAppRunning never falls through into the abort label", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "..", "assets", "installer.nsh"), "utf8");
  const rawLines = source.split(/\r?\n/);
  const lines = rawLines.map((line) => line.trim());

  // Find the ${endif} that closes the ${if} ${FileExists} "$ZsxqAppPath" block. It is
  // the only one indented at macro-body level; deeper ${endif}s close inner ifs.
  const fileExistsAt = rawLines.findIndex((line) => line.includes('${if} ${FileExists} "$ZsxqAppPath"'));
  assert.ok(fileExistsAt >= 0, 'customCheckAppRunning must test ${FileExists} "$ZsxqAppPath"');

  const endifAt = rawLines.findIndex(
    (line, index) => index > fileExistsAt && line === "  ${endif}"
  );
  assert.ok(endifAt > fileExistsAt, "customCheckAppRunning must close the FileExists block with ${endif}");

  const nextMeaningful = lines
    .slice(endifAt + 1)
    .find((line) => line && !line.startsWith(";"));

  assert.equal(
    nextMeaningful,
    "Goto zsxq_running_check_done",
    "the FileExists block must hop over the abort label instead of falling into it"
  );
  assert.match(source, /zsxq_abort_upgrade:[\s\S]*SetErrorLevel 2[\s\S]*Quit/);
  assert.match(source, /zsxq_running_check_done:\s*\r?\n!macroend/);
});
