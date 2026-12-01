"use strict";

const crypto = require("crypto");
const path = require("path");

function isAllowedLocalUrl(rawUrl) {
  if (typeof rawUrl !== "string") return false;
  try {
    const url = new URL(rawUrl);
    return (url.protocol === "http:" || url.protocol === "https:")
      && (url.hostname === "localhost" || url.hostname === "127.0.0.1")
      && !url.username
      && !url.password;
  } catch {
    return false;
  }
}

function getTrustedOrigin(rawUrl) {
  if (!isAllowedLocalUrl(rawUrl)) return "";
  return new URL(rawUrl).origin;
}

function isLoopbackHostname(hostname) {
  const normalized = String(hostname || "").toLowerCase().replace(/^\[|\]$/g, "");
  return normalized === "localhost" || normalized.endsWith(".localhost")
    || normalized === "0.0.0.0" || normalized === "::" || normalized === "::1"
    || /^127\./.test(normalized) || normalized.startsWith("::ffff:");
}

function isSafeExternalUrl(rawUrl) {
  if (typeof rawUrl !== "string") return false;
  try {
    const url = new URL(rawUrl);
    return (url.protocol === "http:" || url.protocol === "https:")
      && !url.username && !url.password
      && !isLoopbackHostname(url.hostname);
  } catch {
    return false;
  }
}

function isAllowedNavigationRoute(route) {
  if (typeof route !== "string" || !route.startsWith("/") || route.startsWith("//")) return false;
  try {
    const url = new URL(route, "http://127.0.0.1");
    return url.origin === "http://127.0.0.1" && url.pathname === route
      && ["/manual", "/terms", "/privacy", "/licenses-notice"].includes(url.pathname);
  } catch {
    return false;
  }
}

function getInlineScriptHashes(html) {
  const hashes = [];
  const pattern = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
  let match;
  while ((match = pattern.exec(html)) !== null) {
    const attributes = match[1];
    const type = /type\s*=\s*["']([^"']+)["']/i.exec(attributes)?.[1]?.toLowerCase();
    if (/\bsrc\s*=/i.test(attributes) || (type && !["module", "text/javascript", "application/javascript"].includes(type))) {
      continue;
    }
    if (!match[2].trim()) continue;
    hashes.push(`'sha256-${crypto.createHash("sha256").update(match[2], "utf8").digest("base64")}'`);
  }
  return [...new Set(hashes)];
}

function getContentSecurityPolicy({ dev = false, inlineScripts = [], backendPort = 8208 } = {}) {
  const scriptSrc = dev
    ? "script-src 'self' 'unsafe-inline' 'unsafe-eval'"
    : ["script-src 'self'", ...inlineScripts].join(" ");
  const connectSrc = dev
    ? "'self' http://127.0.0.1:* http://localhost:* ws://127.0.0.1:* ws://localhost:*"
    : `'self' http://127.0.0.1:${backendPort}`;
  // 图片（本地 BLOB 与远端代理）都由后端端口提供，和前端静态服务不同源。
  // 只写 'self' 会让 <img> 请求被 CSP 直接拦掉：接口能通，图片全空白。
  const imgSrc = dev
    ? "'self' data: blob: https: http://127.0.0.1:* http://localhost:*"
    : `'self' data: blob: https: http://127.0.0.1:${backendPort} http://localhost:${backendPort}`;
  return [
    "default-src 'self'",
    scriptSrc,
    "style-src 'self' 'unsafe-inline'",
    `img-src ${imgSrc}`,
    "font-src 'self' data:",
    `connect-src ${connectSrc}`,
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
  ].join("; ");
}

function isValidGroupId(groupId) {
  if (typeof groupId === "number") return Number.isSafeInteger(groupId) && groupId > 0;
  return typeof groupId === "string" && /^[0-9]+$/.test(groupId) && /[1-9]/.test(groupId);
}

/** 群组下载目录只能位于指定数据库目录下，groupId 不得包含路径片段。 */
function getGroupDownloadsDir(databasesDir, groupId, pathImpl = path) {
  if (typeof databasesDir !== "string" || !databasesDir.trim()) {
    throw new TypeError("databasesDir 必须是非空路径");
  }
  if (!isValidGroupId(groupId)) {
    throw new Error("Invalid groupId");
  }
  const root = pathImpl.resolve(databasesDir);
  const target = pathImpl.resolve(root, String(groupId), "downloads");
  const relative = pathImpl.relative(root, target);
  if (!relative || relative.startsWith(`..${pathImpl.sep}`) || relative === ".." || pathImpl.isAbsolute(relative)) {
    throw new Error("Group download directory escapes databases directory");
  }
  return target;
}

module.exports = {
  getContentSecurityPolicy,
  getGroupDownloadsDir,
  getInlineScriptHashes,
  getTrustedOrigin,
  isAllowedLocalUrl,
  isAllowedNavigationRoute,
  isSafeExternalUrl,
  isValidGroupId,
};
