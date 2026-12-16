"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const path = require("node:path");
const test = require("node:test");
const {
  getContentSecurityPolicy, getGroupDownloadsDir, getInlineScriptHashes, getTrustedOrigin,
  isAllowedLocalUrl, isAllowedNavigationRoute, isSafeExternalUrl, isValidGroupId,
} = require("../../electron/security");

test("groupId accepts only positive decimal IDs without path syntax", () => {
  for (const groupId of [1, 123456789, "1", "123456789", "001"]) {
    assert.equal(isValidGroupId(groupId), true, String(groupId));
  }
  for (const groupId of [
    0, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1,
    "", "0", "000", "-1", "+1", "1.5", "1e3", " 123", "123 ", "123\n",
    "../123", "..\\123", "123/456", "123\\456", "C:\\123", "%32%33%32",
    null, undefined, true, {}, ["123"],
  ]) {
    assert.equal(isValidGroupId(groupId), false, String(groupId));
  }
});

test("group download directory is resolved under databasesDir on Windows and POSIX", () => {
  assert.equal(
    getGroupDownloadsDir("D:\\data\\databases", "123456", path.win32),
    "D:\\data\\databases\\123456\\downloads",
  );
  assert.equal(
    getGroupDownloadsDir("/data/databases", 123456, path.posix),
    "/data/databases/123456/downloads",
  );
  assert.equal(
    getGroupDownloadsDir("/data/databases/", "123456", path.posix),
    "/data/databases/123456/downloads",
  );
});

test("group download directory rejects invalid IDs and roots", () => {
  for (const groupId of ["../outside", "..\\outside", "/outside", "C:\\outside", "123/../../outside", "", 0]) {
    assert.throws(() => getGroupDownloadsDir("/data/databases", groupId, path.posix), /Invalid groupId/, String(groupId));
  }
  for (const root of ["", "   ", null, undefined, 42]) {
    assert.throws(() => getGroupDownloadsDir(root, "123", path.posix), TypeError);
  }
});

test("trusted renderer origins require loopback HTTP and no credentials", () => {
  assert.equal(getTrustedOrigin("http://127.0.0.1:1234/console"), "http://127.0.0.1:1234");
  assert.equal(getTrustedOrigin("https://localhost:3060/console"), "https://localhost:3060");
  for (const url of ["file:///tmp/a.html", "https://example.com", "http://127.0.0.1.evil.test", "http://user@127.0.0.1", "not a url"]) {
    assert.equal(isAllowedLocalUrl(url), false, url);
  }
});

test("external navigation rejects local targets and non-web protocols", () => {
  assert.equal(isSafeExternalUrl("https://example.com/docs"), true);
  for (const url of ["file:///C:/Windows", "javascript:alert(1)", "http://127.0.0.1:8208", "https://user@example.com", "https://[::1]", "http://[::ffff:127.0.0.1]:8208", "https://app.localhost"]) {
    assert.equal(isSafeExternalUrl(url), false, url);
  }
});

test("in-app navigation is restricted to known local routes", () => {
  for (const route of ["/manual", "/terms", "/privacy", "/licenses-notice"]) {
    assert.equal(isAllowedNavigationRoute(route), true);
  }
  for (const route of ["//evil.test", "/settings", "/manual?next=evil", "/terms?next=evil", "https://evil.test", 1]) {
    assert.equal(isAllowedNavigationRoute(route), false);
  }
});

test("production CSP hashes inline Next.js scripts without unsafe-inline/unsafe-eval", () => {
  const script = "console.log('next')";
  const html = `<script>${script}</script><script type="application/json">{"x":1}</script><script src="/app.js"></script>`;
  const hashes = getInlineScriptHashes(html);
  const expected = `'sha256-${crypto.createHash("sha256").update(script).digest("base64")}'`;
  assert.deepEqual(hashes, [expected]);
  const csp = getContentSecurityPolicy({ inlineScripts: hashes });
  assert.ok(csp.includes(`script-src 'self' ${expected}`));
  assert.ok(csp.includes("frame-ancestors 'none'"));
  assert.ok(csp.includes("object-src 'none'"));
  const scriptDirective = csp.split(";").find((item) => item.trim().startsWith("script-src"));
  assert.equal(scriptDirective.includes("unsafe-inline"), false);
  assert.equal(scriptDirective.includes("unsafe-eval"), false);
  assert.ok(csp.includes("connect-src 'self' http://127.0.0.1:8208"));
  // 图片走后端端口（与前端静态服务不同源），必须显式放行，否则整页图片被 CSP 拦掉。
  const imgDirective = csp.split(";").find((item) => item.trim().startsWith("img-src"));
  assert.ok(imgDirective.includes("http://127.0.0.1:8208"), imgDirective);
  assert.ok(imgDirective.includes("http://localhost:8208"), imgDirective);
  assert.equal(csp.includes("http://127.0.0.1:*"), false);
  const devCsp = getContentSecurityPolicy({ dev: true });
  assert.match(devCsp, /unsafe-eval/);
  assert.match(devCsp.split(";").find((item) => item.trim().startsWith("img-src")), /http:\/\/127\.0\.0\.1:\*/);
  assert.match(getContentSecurityPolicy({ backendPort: 9123 }).split(";").find((item) => item.trim().startsWith("img-src")), /http:\/\/127\.0\.0\.1:9123/);
});
