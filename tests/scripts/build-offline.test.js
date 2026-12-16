"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const root = path.join(__dirname, "..", "..");

const readText = (relative) => fs.readFileSync(path.join(root, relative)).toString("latin1");

test("offline build scripts stay ASCII-only with CRLF line endings", () => {
  for (const file of ["scripts/build-offline.bat", "scripts/prepare-offline-cache.bat"]) {
    const buffer = fs.readFileSync(path.join(root, file));
    const nonAscii = [...buffer].filter((byte) => byte > 0x7f);
    assert.equal(nonAscii.length, 0, `${file} contains non-ASCII bytes`);

    const text = buffer.toString("latin1");
    const lf = (text.match(/\n/g) || []).length;
    const crlf = (text.match(/\r\n/g) || []).length;
    assert.equal(lf, crlf, `${file} mixes LF and CRLF line endings`);
  }
});

test("offline build always packages with a local electronDist", () => {
  const script = readText("scripts/build-offline.bat");

  // The runtime must be staged from an already-downloaded zip...
  assert.match(script, /scripts\\prepare-electron-dist\.ps1/);
  // ...and every packaging call must carry electronDist.
  const calls = script.match(/npx\.cmd --no-install electron-builder/g) || [];
  assert.equal(calls.length, 1, "expected exactly one electron-builder invocation");
  assert.match(script, /--config\.electronDist="%ELECTRON_DIST_DIR%"/);

  // Regression guard: the old fallback ran electron-builder without electronDist.
  // It made electron-builder fetch SHASUMS256.txt and hang for the full 600s
  // request timeout on offline machines before failing.
  assert.doesNotMatch(script, /electronDist not staged/);
});

test("offline cache preparation stages the Electron runtime instead of printing manual steps", () => {
  const script = readText("scripts/prepare-offline-cache.bat");
  assert.match(script, /scripts\\prepare-electron-dist\.ps1/);
  assert.doesNotMatch(script, /xcopy \/E "path\\to\\electron/);
});
