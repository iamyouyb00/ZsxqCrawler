# 安全策略

> 本文件说明本项目的威胁模型、已实现的防线、**已知限制**与漏洞上报方式。
> 数据存储口径见[数据字典](docs/数据字典.md)，授权与分发边界见[商业与合规](docs/商业与合规.md)。

---

## 1. 威胁模型

知识星球数据采集器是**本机单用户桌面应用**：Electron 外壳 + FastAPI 后端子进程 + SQLite。
没有服务端、没有多租户、不上传任何遥测。需要防的是四类：

| 风险 | 具体场景 |
|------|----------|
| 本机越权访问 | 局域网内其它机器、浏览器里的恶意网页调用 `127.0.0.1:8208` 的 API |
| 凭据泄露 | Cookie、激活码私钥被写进日志、导出包、仓库或明文配置 |
| 任意文件读写 / SSRF | 通过图片 URL、文章外站抓取、`groupId` 参数访问内网或本机文件 |
| 渲染进程被攻破 | 抓回来的内容里含脚本，在渲染进程里拿到 Node 能力 |

**明确不在范围内**：已取得本机管理员权限的攻击者、物理接触、平台侧的账号封禁风险。

---

## 2. 已实现的防线

### 2.1 渲染进程（Electron）

- `nodeIntegration: false`、`contextIsolation: true`、`sandbox: true`、`webSecurity: true`，
  只通过 `preload.js` 暴露最小同步 IPC（端口 + 令牌），页面拿不到 `require`。
- 每次启动生成随机令牌，**只注入受信任页面**并传给本地后端。
- CSP 由 `electron/security.js` 的 `getContentSecurityPolicy()` 生成：生产环境
  `script-src 'self'` + 内联脚本 sha256 白名单，`object-src 'none'`、`frame-ancestors 'none'`、
  `base-uri 'self'`；`img-src` 显式带上后端端口（否则安装版图片全白，见 `AGENTS.md` §1.6）。
- 导航白名单：`will-navigate` 只放行同源 `/manual`、`/terms`、`/privacy`、`/licenses-notice`；
  外部链接走系统浏览器，不在应用内打开。
- 本地地址校验只接受 `localhost` / `127.0.0.1`，且拒绝带用户名密码的 URL。

### 2.2 本机 API

- 中间件 `require_api_token`：除 `/api/health` 与 `OPTIONS` 外，所有请求必须带
  `X-API-Token`（或 `access_token` 查询参数），比较用 `secrets.compare_digest`（防时序侧信道）。
- CORS `allow_origins=["*"]` 但 `allow_credentials=False`——鉴权只靠令牌，不靠 Cookie，
  因此任意源在无令牌时仍被拒。
- **未设置 `ZSXQ_API_TOKEN` 时不校验**：这是为「直接 `uvicorn` 跑后端调试」保留的兼容路径，
  桌面端始终注入令牌。若你把后端暴露到非回环地址，必须先设这个变量。

### 2.3 出网（SSRF 与任意文件读取）

- 图片代理 `/api/proxy-image`：仅 HTTPS、仅默认端口 443、**域名必须在 `TRUSTED_IMAGE_HOSTS`
  白名单内**、DNS 解析结果必须全部是公网地址（`ipaddress.is_global`）；
  缓存命中前也重新校验，避免缓存键变成任意文件读取入口；响应带 `X-Content-Type-Options: nosniff`。
- 文章外站抓取 `_validate_public_https_url`：同样的 HTTPS + 公网校验，手动跟随重定向 ≤6 跳，
  **跨源时剥离** `cookie`、`authorization`、`x-api-token`、`x-signature`、`origin`、`referer`、`host`。
- 路径穿越：`getGroupDownloadsDir()` 要求 `groupId` 为纯数字，且解析结果必须落在
  `databases/` 之下，否则抛错。
- 失败负缓存 TTL 60 秒，避免坏地址反复等待超时。

### 2.4 凭据与密钥

- 平台 Cookie 落盘**加密**：`config.toml` 的 `[auth] cookie` 与账号库 `accounts.cookie`
  都是 Windows DPAPI 密文（前缀 `dpapi:v1:`），读取统一走 `open_field()`，写入统一走 `seal()`。
- 取 Cookie 走 `get_primary_cookie()`：先校验格式（必含 `name=value`、长度 ≥20），跳过已判定
  401 的值再回退账号库；启动时 `_heal_config_cookie()` 自愈一次。
- 日志与接口回显**禁止**打印 Cookie 明文。
- 激活码：`ZSXQ2.<payload>.<signature>`，RSA-2048 + PKCS#1 v1.5 + SHA-256，客户端只内置公钥；
  私钥在发行方 `secrets/license_private_key.json`，已被 `.gitignore` 排除。
  每次读授权状态都重新验签，改 `licenses.db` 无效。
- 导出包只含 `output/databases/<gid>/` 下的群库与 `group_meta.json`，
  **不含** `config.toml`、`accounts.json`、`licenses.db`。

### 2.5 供应链

- 依赖只从 npm 与 PyPI 官方源获取；离线打包脚本 `scripts/build-offline.bat` 全程禁网，
  只消费本地缓存，Electron 运行时按 sha256 校验。
- `scripts/prepare-ffmpeg.js` 只做本地文件 sha256 校验后复制，不下载任何二进制。

---

## 3. 已知限制（不要当成漏洞重复上报）

| 限制 | 说明 |
|------|------|
| 非 Windows 平台 Cookie 明文 | 没有等价的系统级加密方案，且离线打包不允许新增依赖；该平台仅保持明文并告警 |
| DPAPI 绑定当前用户 | 换 Windows 账号或迁移机器后密文无法解开，需重新填 Cookie |
| 后端未设令牌即不校验 | 仅在直连调试场景；桌面端始终注入 |
| 授权体系当前默认关闭 | `ZSXQ_LICENSE_DISABLED` 默认 `1`（试用无限长），不是绕过 |
| 平台风控 1059 | 属于业务风险不是安全漏洞，处置见 `AGENTS.md` §1.10 |
| 无自动更新 | 安装包需手动下载覆盖，不存在更新链路被劫持的风险面 |

---

## 4. 上报漏洞

1. **不要**开公开 issue 描述可利用细节。
2. 用 GitHub 仓库 <https://github.com/iamyouyb00/ZsxqCrawler> 的
   **Security → Report a vulnerability**（私密安全通告）提交，或直接联系维护者。
3. 请附：版本号（「授权与关于」页可见）、复现步骤、影响面（能否读取本地文件 / 是否泄露 Cookie /
   是否需要本机交互）、建议修复方向。
4. 处置时限：确认后 7 天内给初步结论，30 天内发布修复版本并在 `CHANGELOG.md` 记录
   （修复前不公开细节）。

---

## 5. 自检入口

```powershell
# 安全相关回归（令牌、路径穿越、URL 校验、凭据加密）
.\.venv\Scripts\python.exe -m pytest tests\backend\test_security_hardening.py tests\test_secret_store.py -q
# Electron 侧 CSP 与导航白名单
node --test electron\security.test.js
# 全量门禁
.\.venv\Scripts\python.exe scripts\static_check.py
```

改动涉及 `electron/security.js`、`backend/main.py` 中间件、`image_cache_manager.validate_image_url`、
`crawl_helpers._validate_public_https_url`、`secret_store` 中任意一处时，必须同步更新本文件。