# AGENTS.md

面向在本仓库里改代码的 AI/人类协作者。这里只写**跨会话仍然成立的重要结论与决策**，
操作步骤类内容看 [`docs/开发指南.md`](docs/开发指南.md)、[`docs/测试手册.md`](docs/测试手册.md)、
[`docs/维护手册.md`](docs/维护手册.md)；表与字段看 [`docs/数据字典.md`](docs/数据字典.md)；
安全边界看 [`SECURITY.md`](SECURITY.md)；文档总索引见 [`docs/README.md`](docs/README.md)
（新增/删除/合并文档必须先改它，否则 `doc-links` 检查会失败）。

| 项目 | 内容 |
|------|------|
| 技术栈 | FastAPI 后端（`backend/`）+ Next.js 静态导出前端（`frontend/`）+ Electron 外壳（`electron/`） |
| 数据 | SQLite，按社群分三库（话题/文件/专栏）+ `config.toml` + `accounts.json` |
| 测试入口 | `scripts/run_module_tests.py`（按模块）、`pytest tests/`（全量）、`scripts/static_check.py`（静态门禁） |
| 前端规则 | 见 [`frontend/AGENTS.md`](frontend/AGENTS.md)（Next.js 版本差异警告，改前端前必读） |

---

## 1. 图片入库：口径与失败分类（最重要）

这部分历史上反复出问题，**任何涉及图片、采集、任务、续跑的改动都要先读这一节**。

### 1.0 按需保存策略（当前产品行为）

- 手动采集与定时采集共用 `[crawl] auto_save_images`，默认 `false`；关闭时只保存 URL。
- `/api/proxy-image` 只做安全代理与文件缓存，**不得**浏览时隐式回填 BLOB。
- 每个话题的开关开启后立即创建 `topic_image_save` 任务；关闭必须停止任务并删除该话题 BLOB。
- UI 图片的 `source` 字段只有 `local`（数据库 BLOB）与 `network`（远程安全代理）；文件缓存不算 local。
- 话题任务不写群级 `image_backfill_progress`，也不参与启动续跑；关闭删除与 BLOB/失败元数据写入必须共用话题锁。

### 1.1 「100% 入库」的唯一口径

- **唯一判据是 `pending == 0`**，不要用「任务显示完成」「处理了 N 张」判断。
- `pending` 定义：`image_data IS NULL` 且 `COALESCE(original_url, large_url, thumbnail_url)` 非空
  且 `blob_skip_at IS NULL`。
- 两个分母必须区分清楚：
  - 全量口径 = `total`：包含话题已被平台删除的图，**物理上不可能 100%**；
  - 可入库口径 = `stored + pending`（跳过项不参与），真实目标是这一口径 100%。
- 出现在导出/统计里的 `stored` 必须是**真图 BLOB**，不是 1734 字节防盗链占位图。

### 1.2 失败必须分三类，不能一刀切判死

| 类别 | 触发条件 | 处理 | 是否写 `blob_skip_at` |
|------|----------|------|----------------------|
| 内容级不可恢复 | `1007`=话题不存在/已删除、`1011`=作者被拉黑、刷新成功但详情里已无此图、老库无 `topic_id` 之外的确证缺失 | `mark_images_unrecoverable()` | **写**，立即跳过 |
| 平台临时风控 | `code=1059` → `status=rate_limited` | `mark_image_failure(..., mark_skip=False)` 只计数；同话题累计到 `IMAGE_REFRESH_BLOCK_LIMIT` 熔断长休眠 | **绝不写** |
| 系统级临时故障 | 连接异常/超时、HTTP `408/425/429`、`5xx`、坏 JSON、HTTP 200 但缺 `topic`（被拦截页顶替） | 单次刷新内退避重试（≤ `GLOBAL_API_MAX_RETRIES`=10），耗尽返回 `status=transient`；调用方只计数 | **绝不写** |

**决策依据**：真实取证显示，一轮 60 次失败对应的图片事后重放，结果全是
「`deleted(1007)`」或「下载成功」——当轮失败来自系统级瞬时故障，不是坏图。
所以把瞬时故障算成单图失败会把可救回的图永久钉死，这是本轮修复的核心。

只有**拿到明确 API 应答的内容级失败**（明确 4xx + 业务码）才走默认
`mark_skip=True`，累计到 `IMAGE_FAIL_MARK_LIMIT`=3 才跳过；`retry-skipped`
入口可清零标记重新排队。下载成功时 `store_image()` 会把 `blob_fail_count` 清零。

### 1.3 已知坑

- **过期图片签名**：过期 URL 下载会返回 HTTP 200 的 **1734 字节占位 JPEG**
  （MD5 固定）。`download_image_bytes()` 会抛「知识星球防盗链占位图」，这不是真图，
  不能入库。正确链路：发现过期 → 刷新话题详情拿新签名 → 再下载。
- **`fetch_url()` 吞异常返回 `None`**：这是"没入库却看不出原因"的观测缺口，
  排查时要靠 `backend/image_blob_store.py` 的 `blob_fail_count` 与临时诊断脚本还原。
- **跳过标记可能写不进去**：`mark_images_unrecoverable()` 返回三态——`>=0` 成功（行数）、
  `SKIP_MARK_FAILED(-1)` 写库失败。同进程第二个写连接持锁时 SQLite **立即**返回
  `database is locked`（不等 busy_timeout，避免自死锁），函数内部做了有界重试仍可能失败。
  调用方**只有成功才能计 skipped**，否则日志会虚报（曾出现「日志跳过 324 / 库里 169 行」），
  而且那些图仍留在 pending，下一轮会把确认的死链再请求一遍。回归测试
  `tests/backend/test_image_skip_mark_persistence.py`。
- **手动停止 ≠ 中断**：`image_backfill_progress` 的 `state=stopped` 表示用户点了「停止」，
  启动续跑（`list_incomplete_groups()` 只认 `running`）不会捞它；崩溃/关窗/达上限仍留
  `running`，下次启动自动续跑。写入口只有 `POST /api/tasks/{id}/stop` →
  `mark_image_backfill_stopped()`，不要在任务线程里自己判。收尾批次还会写一次
  `update_progress`，其 UPSERT 用 `CASE` 保证 `stopped` 不被 `running` 顶掉；用户再点
  「图片入库」时 `mark_running()` 会改回 `running` 并重新计数。回归测试
  `tests/backend/test_image_backfill_progress.py`（`test_mark_stopped_excluded_from_resume` 等 4 项）。
- **话题批量入库必须原子**：`import_topic_data(..., atomic=True)`（SAVEPOINT/ROLLBACK），
  否则失败会留下半成品话题并虚报成功；`store_batch_data` 已按此实现并把失败计入 `stats['errors']`。
- **长任务不要挂在后端进程里**：后端 uvicorn 曾被外部终止（无崩溃栈），全量图片入库要用
  脱离会话的独立进程（后台 shell / `start /b`），并写进度表 `image_backfill_progress`。
- **节流**：图片入库走 `backend/crawl_pacing.py`，默认请求间隔 5–10s、每 10 页
  （约 200 请求）长休眠 5–10 分钟，实测约 **0.15 张/秒**（旧默认 2–5s 时为约 0.3 张/秒）。
  全量数千张需要十几小时，不要以为卡死。默认值在 `CRAWL_SETTING_DEFAULTS`
  （v1.0.1 起由 2–5s / 180–300s / 15 页改为 5–10s / 300–600s / 10 页）。
- **页面请求必须用只读连接**：`ZSXQDatabase(readonly=True)` 以 `mode=ro` 打开，跳过全部
  建表 DDL 与迁移；话题详情、群统计、列表、精华、断层分析都用它，只有采集/入库/重置这类
  写路径才开可写连接。1.43 GB 的库上任何一次意外写事务都会被放大成秒级锁占用，把采集
  写入顶成 `database is locked`。
- **写入遇锁必须有界重试**：`import_topic_data()` 与 `store_batch_data()` 的轻量同步、
  补录评论、整批 `commit` 都走 5 次尝试 / 0.2→0.4→0.5s 退避；只对 locked/busy 重试，
  其它异常立即抛出。重试前不要回滚——整批共用一个隐式事务，回滚会丢掉本批已成功的写入。
- **平台收藏同步只增不减 + 桌面端取消收藏黑名单**：`replace_platform_favorites()` 永不
  `DELETE`——网页端取消收藏、原帖被删除甚至网页收藏被清空，本地之前同步的收藏都继续保留；
  不管翻页是否收敛都只做增量 upsert（`complete` 只进返回/日志，`removed` 恒 0）。
  桌面端取消收藏走 `DELETE /api/groups/{id}/favorites/{topic_id}` → `remove_favorite()`：
  同时删除 `topic_favorites` 与 `platform_favorites`，并写 `favorite_removals` 黑名单；
  之后同步平台收藏会跳过黑名单里的 `topic_id`（不会被重新加回），再次手动收藏
  （`add_local_favorite()`）会清除该黑名单。回归测试 `tests/backend/test_favorites_sync_guard.py`
  与 `tests/backend/test_favorites_union.py`。
- Cookie 偶发 `code=401, Unauthorized` 但配置内 Cookie 仍能拉图时，优先核对账号库回退逻辑，
  不要直接判"Cookie 全失效"。

### 1.4 关键常量（实现落在 `backend/image_routes.py`）

| 常量 | 值 | 含义 |
|------|----|------|
| `IMAGE_FAIL_MARK_LIMIT` | 3 | 内容级失败达此次数才写 `blob_skip_at` |
| `IMAGE_REFRESH_BLOCK_LIMIT` | 6 | 同轮连续多少个话题风控即熔断长休眠 |
| `IMAGE_BACKFILL_MAX_COOLDOWNS` | 3 | 本轮最多长休眠几次，超过即停本轮 |
| `IMAGE_BACKFILL_MAX_CONSECUTIVE_FAILURES` | 20 | 连续内容级失败熔断阈值 |
| `IMAGE_AUTO_BACKFILL_LIMIT` | 300 | 采集后自动回填单次上限 |
| `GLOBAL_API_MAX_RETRIES` | 10 | 1059/临时故障单次刷新内的最大重试次数 |
| `TRANSIENT_HTTP_STATUS` | `{408, 425, 429}` | 判为临时故障的 HTTP 状态 |
| `TOPIC_GONE_ERROR_CODES` | `(1007, 1011)` | 判为内容级不可恢复的业务码 |

### 1.5 离线构建指南（New）

操作步骤（环境要求、三条打包路径、环境变量、安装路径、排错清单）见
[`docs/打包指导.md`](docs/打包指导.md)；本节只记录会反复踩的结论。

此章节记录纯离线构建的最佳实践、资源预置要求以及常见避坑点。

#### 1.5.1 `scripts\build-offline.bat`：完全离线 Windows 构建脚本

- **硬禁网络**：脚本通过 `npm_config_offline=true`、`ELECTRON_SKIP_BINARY_DOWNLOAD=1`、`PIP_NO_INDEX=1`、`PUBLISH=never` 等环境变量完全禁网。
- **资源预置要求**：脚本**绝不联网**，必须在有网环境先运行 `scripts\prepare-offline-cache.bat` 填充所有缓存。
- **关键环境变量**：
  - `OFFLINE_DIR`：本地缓存根目录（默认 `.offline`）
  - `SKIP_NPM_CI`：默认 `1`，复用已装 `node_modules`；`0` 时需要完整 `npm_config_cache` 并已运行 `npm ci --offline`
  - `SKIP_PIP_INSTALL`：默认 `1`，复用 `.venv-build`；`0` 时需要 `%OFFLINE_DIR%\wheels` 含构建依赖
  - `ELECTRON_DIST_DIR`：本地 Electron 运行时目录（含 `electron.exe` + `resources/` + `locales/` + `*.dll`）。若不传，脚本退化为只用 `%LOCALAPPDATA%\electron\Cache` + `%LOCALAPPDATA%\electron-builder\Cache`（仍不联网）
  - `PUBLISH=never` / `ELECTRON_PUBLISH=never`：禁止发布
  - `CSC_IDENTITY_AUTO_DISCOVERY=false` + 清空 `WIN_CSC_LINK/WIN_CSC_KEY_PASSWORD`：不签名
- **输出产物**：`dist\ZsxqCrawler-Setup-*.exe`、`dist\ZsxqCrawler-*-portable.exe`、`dist\win-unpacked\`
- **常见避坑**：
  - `ETIMEDOUT` 多为瞬时问题，重试 `npx --no-install electron-builder --win --x64` 通常能解决
  - `electronDist` 必须包含完整 electron 运行时，而不仅仅是 `electron.exe`
  - `pip --no-index` 需 wheelhouse 完整（`hatchling`、`pyinstaller` 等）；默认 `SKIP_PIP_INSTALL=1` 最省
  - `npm.cmd ci --offline` 要求 `npm_config_cache` 已被 `prepare-offline-cache.bat` 填充，否则明确失败而非下载
  - **出包一律用管理员终端**，出问题先读 `docs/打包指导.md` 第 7 节，别再从头排一遍。
    最费时的那个坑：`⨯ dist\ZsxqCrawler-Setup-*.exe process failed 2` 不是代码问题，是
    **当前终端没有管理员权限**。electron-builder 生成卸载器时会先编译一个
    `BUILD_UNINSTALLER` stub 并带 `__COMPAT_LAYER=RunAsInvoker` 直接运行它；stub 的
    `.onInit` 第一步就是 `SetOutPath $INSTDIR`（perMachine 下 =
    `C:\Program Files\<productName>`），非提升进程建不出这个目录，静默安装模式直接
    `exit 2`，于是 `dist` 里只剩 ~230 KB 的空壳 Setup、没有 `.blockmap`，连 portable 也拿不到。
    判据：`C:\Program Files\<productName>` 不存在 + 当前会话是
    `Mandatory Label\Medium Mandatory Level`。提权方式
    `Start-Process cmd -Verb RunAs -ArgumentList '/c','scripts\build-offline.bat'`；
    同一份代码提权后即可正常出包（实测 149.8 MB Setup + blockmap + 139.1 MB portable）。
    已排除、不必再试的方向：杀旧进程、`perMachine=false`、`assets\installer.nsh` 的
    `customCheckAppRunning`、`%TEMP%` 写权限、杀软拦截——这些改动都不影响该退出码。
  - **打包报 `EPERM`/`EBUSY`/`Cannot delete`**：已安装版或 `dist\win-unpacked` 里的
    `electron.exe` / `zsxq-backend.exe` 正在运行，Windows 锁住了文件。先彻底退出应用
    （含托盘、残留 `zsxq-backend.exe`），再重新打包。`build-offline.bat` 现在会在
    `[4/4]` 前预检这两个文件，被占用时直接给出明确错误而不是让 electron-builder 抛异常。
  - **`npm run build:win`（`scripts\build.bat`）失败**：该脚本第 3 步 `npm ci` 需要联网。
    无网/弱网环境请改用 `scripts\build-offline.bat`；或设 `SKIP_NPM_CI=1` 复用已有
    `node_modules`。失败时脚本会打印提示指向离线脚本。
  - **离线打包卡住约 10 分钟后报 `Timeout awaiting 'request' for 600000ms`**：
    `electronDist` 未 staging 时，electron-builder 会先联网校验下载缓存
    （取 `SHASUMS256.txt`），禁网环境下一直等到 600s 请求超时才失败，看起来像「卡住」。
    现在 `scripts\build-offline.bat` 在打包前调用
    `scripts\prepare-electron-dist.ps1`，从 `%LOCALAPPDATA%\electron\Cache` 里
    已有的 `electron-v*-win32-x64.zip` 解出 `%ELECTRON_DIST_DIR%`（校验 sha256，
    版本不符自动重解）；本地没有 zip 时立即报错退出，绝不再回退到联网分支。
    `prepare-offline-cache.bat` 的第 4 步也会真正执行 staging，而不是只打印提示。
  - **端口/进程冲突**：`%TEMP%\zsxq_e2e*` 下的 E2E 测试应用会拉起
    `zsxq-backend.exe` 并占用后端端口。打包前用
    `taskkill /F /T /PID <父进程PID>` 清理整棵进程树。

#### 1.5.2 编码规范（Windows cmd + Python）

- **Windows cmd `.bat` 脚本**：必须 ASCII-only + CRLF（符合 `.gitattributes *.bat eol=crlf`）。使用 `chcp 936` 配合中文输出时注意编码，或全部转为纯 ASCII。
- **Python 脚本**：始终在开头设 `PYTHONIOENCODING=utf-8`，或使用 `$OutputEncoding=[Console]::OutputEncoding=[System.Text.Encoding]::UTF8`（PowerShell 场景）。
- **统一输出建议**：
  - cmd：`chcp 936` + 关键输出转码或避免中文日志
  - PowerShell：`$OutputEncoding=[Console]::OutputEncoding=[System.Text.Encoding]::UTF8`
  - Python：`PYTHONIOENCODING=utf-8`
- **已验证**：`scripts/build-offline.bat` 为 ASCII-only + CRLF，0 non-ASCII 字符，通过 `.gitattributes` 校验。

### 1.6 图片墙显示：抖动与「本地图迟迟不加载」

这两类现象都出在前端并发与后端线程池，不在入库链路，排查时不要先去查 `pending`。

| 现象 | 真实机制 | 修复位置 |
|------|----------|----------|
| 图片反复闪烁/抖动 | 失败一次就切换来源（local→network）并替换 DOM 元素，重新发起请求；修复入口插在文档流里，出现/消失改变高度 | `ImageGallery.tsx`：来源只由 props 决定、`<img>` 常驻、失败就地重试、修复入口改浮层 |
| 显示「本地」但迟迟不加载 | 浏览器对同一 origin 只开 6 条连接；网络图走 `/api/proxy-image` 每次要等远端（最长 20s）。一个群 8000 张图只有几百张入库，翻到图片多的一页时 6 条连接全被代理请求占满，本地 BLOB 排在队尾 | 前端 `image-load-queue.ts` 本地/网络分流限流（本地 4 + 网络 2，合计不超过同源 6）；后端 `image_request_pool.py` 让代理下载走独立执行器，不占默认 40 线程池 |
| **安装版整页图片全白**（开发模式正常） | 打包后前端由静态服务在随机端口提供，图片全部来自 `http://127.0.0.1:<backendPort>`，与页面**不同源**。CSP 的 `img-src` 若只写 `'self'`，浏览器会在发起请求前就拦掉所有 `<img>`：接口正常、控制台报 `violates ... img-src`、后端日志里**收不到任何图片请求** | `electron/security.js` 的 `getContentSecurityPolicy()`：`img-src` 必须显式带上 `http://127.0.0.1:<backendPort>`（dev 用 `http://127.0.0.1:*`）；回归用例在 `tests/electron/security.test.js` |

关键约束：

- 代理下载**必须**用 `image_request_pool.get_proxy_executor()`，不能再用 `asyncio.to_thread`
  （默认线程池被占满会让同进程所有同步端点排队）。
- 失败负缓存 TTL 60s，只挡「反复重试等超时」，下载成功会清掉。
- 图片并发名额在 `onLoad/onError` 后必须立即 `release()`，否则 6 个名额会被已加载的图长期占死。

### 1.7 界面信息架构（改名前请先读）

侧栏顺序：概览 / 社群管理 / 采集中心 / 数据中心 / 账号中心 / **调试测试（`/settings`）** / 授权与关于 / 使用手册。

- **采集与下载节奏在采集中心**：`CollectionPacingCards` 是 `CrawlSettingsDialog`、`DownloadSettingsDialog` 的唯一挂载点；
  这两个弹窗的 `DialogContent` 必须保留 `max-h-[calc(100dvh-2rem)]` + `grid-rows-[auto_minmax(0,1fr)_auto]` + 中段
  `min-h-0 overflow-y-auto`，否则窗口不够高时「保存」按钮会跑到屏幕外（基础类是 grid，不要改成 flex 行）。
- **开机自启只有一条状态链**：`electron/auto-launch.js`（偏好存 `<userData>/desktop-preferences.json`，启动时 `sync()`
  把注册项对齐到当前 exe）。UI 入口是「授权与关于 → 系统集成」的 `AutoLaunchCard`，与原生菜单
  `File → Auto Start at Login` 共用同一状态；不要把它再加回设置弹窗，也不要直接读写 `getLoginItemSettings()` 判断状态
  （按 exe 路径匹配，换目录必失真）。
- **调试测试页只放技术项**：Cookie / 命令行群组 ID / 库路径 / 底层延迟（`DebugSettingsDialog`）、数据目录、MCP 提示词。
- **概览页（`/console`）轮询只读本地**：每轮先打 `GET /api/overview/revision`（后端内存计数，不碰数据库），
  `revision` 没变就直接返回，不再拉 `/api/database/stats`；变了才走 `getDatabaseStats` + `getLocalGroups`（`include_remote=false`），
  群统计再按「话题总数 + 最新话题时间」指纹二次过滤；平台群列表只在进页面一次和「同步账号信息」按钮时拉。
  轮询必须带 `pauseWhenHidden`，并按「有活跃任务 / 空闲」切换节奏（指纹 5s/30s、任务列表 5s/30s）。
  违反这条会让应用常驻托盘时整夜空转：实测一晚 2537 次本地 `/api/groups` 调用触发 167 次平台探测、
  167 次 `code=1059`，账号被长期按在限流区（`fetch_groups_from_api` 是裸 `requests.get`，不接采集节流）。
- **验证轮询不能看隐藏态日志**：`ui_pause_when_hidden=true`（默认）时窗口不可见就不发请求，
  用脚本后台拉起应用（窗口不显示）再数日志，会看到 `/api/overview/revision`、`/api/tasks` 全为 0，
  从而误判"poller 没发请求"。要么把 `[runtime] ui_pause_when_hidden=false` 临时写进 `config.toml` 再重启，
  要么把窗口显示出来。实测（可见态、空闲、无任务）：指纹 30s/次、任务列表 30s/次，
  2.5 分钟 14 次 `/api/overview/revision` + 7 次 `/api/tasks`，`/api/database/stats` 只在 revision 变化时出现；
  有任务时这两条升到 5s/次。全程不产生平台请求。
- **revision 只在"数据真的可能变了"时 +1**：`runtime_state.bump_data_revision()` 只在任务进入
  `completed/failed/cancelled`（`update_task` 收尾）、`/api/import/confirm*` 成功、删除群/话题/文件库、
  重置全部数据之后调用。`running` 之类的中间状态推进修订号等于没做优化（前端每轮都会刷新）。
  回归 `tests/backend/test_overview_revision.py`（4 项）。
- **后台刷新参数统一在 `[runtime]` 段**（`backend/runtime_settings.py`）：间隔毫秒、TTL 秒、
  手动同步冷却、出网闸门开关。默认值必须等于历史写死的常量（`groups_cache_ttl=60`、
  `groups_failure_ttl=30`、`account_detect_ttl=300`、`account_detect_failure_ttl=30`），否则升级会静默改变行为。
  读取走 `load_runtime_settings()`（2 秒进程内缓存）；保存后必须调 `invalidate_runtime_settings_cache()`，
  保证"不重启生效"。UI 唯一入口：采集中心 `CollectionPacingCards` →「后台刷新与探测」→ `RuntimeSettingsDialog`。
- **每个可调参数都要写清「改了会怎样」**：设置项旁边必须有说明（调大/调小的后果、单位换算、
  影响哪条链路）。新增参数不写说明会被 `tests/frontend/settings-hints.test.mjs` 拦下。
  另外**不允许出现改了不生效的控件**：下载设置的「每批文件数」在后端只有 `download_files_per_batch`
  一个字段（`/api/settings/downloader` 的 `long_delay_interval`），不能再单独摆一个输入框。
  这类"看着能调、其实没提交"的控件比缺说明更坑，合并前实测过：改它保存后接口里根本没有该字段。
- **出网闸门（`backend/request_gate.py`）three 条硬约束**：只让"最小间隔"、**不把采集长休眠算进去**
  （否则概览页会被排过 12s 超时）；等待有上限，超时**降级放行**不报错；用户手动同步（`via_user=True`）不过闸门。
  采集侧登记在 `CrawlPacer.next_delay()`，探测侧登记/等待在 `fetch_groups_from_api(via_user=)`。
  默认关闭（`share_request_gate=false`）。回归 `tests/backend/test_runtime_settings.py`（7 项）。
- **启动补跑必须落盘去重**：`schedule_manager` 的 `_fired_sessions`（「该时段实例已补跑过」）要写进
  `schedule_history.json`（键 `fired_sessions`，`prune_session_keys()` 只留今天/昨天/明天）。只放内存的话
  每次重启都会把当天跑完的时段再补一遍：实测 3 分钟重启两次 → 同一 08:00-09:00 补采两次，附带两次平台
  `1059`。回归 `tests/backend/test_schedule_catch_up.py::test_catch_up_not_repeated_after_restart`。

---

## 1.8 视频不下载、不入库（v1.0.0 起的硬约定）

- 采集流程**不再调用**视频下载，也不再请求 m3u8 / 调用 ffmpeg；
  `downloadVideos` 请求字段仅为兼容旧前端保留，后端赋值处已删除，传什么都无效。
  原 `_download_column_video()`（195 行 m3u8 + `subprocess` 实现）已在第五刀删除——
  它当时已是零调用死代码，留着与本节约定互斥，等于给后来人留了一条"看起来还能走"的路。
- `zsxq_columns_database._insert_video()` 已改成 no-op：采集、导入都不会再写 `videos` 表。
  封面仍按图片缓存（`image_cache_manager.download_and_cache`）落到 images 目录，但不写库。
- `videos` 表**保留**在 schema 里只读：旧库的历史行还能被 `get_topic_videos()` 读出，
  前端视频区块与 `getLocalVideoUrl` 仍在（数据存在才显示），不要再往表里写。
- 历史数据清理用 `scripts/purge_videos.py`：默认只读预览，`--apply` 才删 `videos` 行与
  `column_videos/`；判定口径与代码一致（只处理纯数字群目录）。
- 回归用例 `tests/backend/test_columns_video_policy.py`（3 项）锁住「不写 videos / 图片仍入库 /
  旧行仍可读」。改了采集详情入库逻辑要先跑它。

---

## 1.9 授权与凭据（改这块前必读）

### 授权（`backend/license_*.py`）

- 激活码格式 `ZSXQ2.<payload>.<signature>`：payload 明文五段 `kid|edition|expires|machine|serial`，
  signature 是 **RSA-2048 + PKCS#1 v1.5 + SHA-256**。客户端只有公钥（`license_keys.py`），
  私钥在发行方机器 `secrets/license_private_key.json`（`.gitignore`，绝不入库）。
- **不要**再引入「客户端本地自签」或对称密钥：v1 就是这么做的，任意 8 字符都能激活。
- 激活时校验签名 + 机器绑定 + 到期日；`get_license_status()` 每次读库都会拿
  `license_key` 原文重新验签，改 `licenses.db` 无效。旧 v1 激活码一律失效。
- 签发：`python scripts/issue_license.py issue --edition pro --days 365 --machine <机器码>`；
  换密钥：`genkey --kid k2` 后把公钥填进 `license_keys.py`，旧 kid 保留。
- 功能拦截：导出类接口挂 `require_export_license` → `check_feature_access("export")`。
  **当前默认关闭授权体系**：`ZSXQ_LICENSE_DISABLED` 默认 `1`，试用期无限长、所有功能放行；
  要恢复正式校验，设 `ZSXQ_LICENSE_DISABLED=0`，再按需设 `ZSXQ_LICENSE_ENFORCE=1`。
- 回归：`tests/backend/test_license_signature.py`（含「任意字符串不能激活」「改库无效」
  「导出接口必须挂闸门」「临时关闭时试用无限长」）。改授权必须先跑它。

### 凭据（`backend/secret_store.py`）

- `config.toml` 的 `[auth] cookie` 与账号库 `accounts.cookie` **落盘必须是密文**
  （Windows DPAPI，前缀 `dpapi:v1:`）。读取路径统一 `open_field()`，写入路径统一 `seal()`。
- **Cookie 要用 `get_primary_cookie()` 取，不要直接读 `config.toml`**：它会先校验
  `_cookie_looks_valid()`（真 Cookie 必含 `name=value`、长度 ≥20），已判定 401 的跳过，
  然后回退到账号库。真实机器上出现过 `[auth] cookie` 只有 16 个字符、没有 `=` 的坏值，
  拿它请求必然是 401，页面「平台群同步」每次白跑一次。
- **启动自愈**：`_heal_config_cookie()` 在 lifespan 里跑一次——config 的 Cookie 格式坏或已
  确认 401、而账号库里有合法值时，用后者加密写回 config.toml（留
  `config.toml.bak-cookie-<时间戳>` 备份），并清账号探测缓存与爬虫实例。每进程只尝试一次，
  账号库也没有合法值时不动配置。回归 `tests/backend/test_cookie_fallback_and_sync.py`。
- 历史明文自动迁移：`load_config()` 首次读取时就地改写 config.toml；
  `AccountsSQLManager._ensure_schema()` 启动时把账号库明文行加密。都不需要手工脚本。
- 非 Windows 平台没有等价系统方案且离线打包不允许新依赖，那里保持明文并告警——
  这是已知限制，不要在文档里写成「已加密」。
- 回归：`tests/backend/test_secret_store.py`。**不要**在日志、异常、接口回显里打印 Cookie 明文。

---

## 1.10 平台风控（1059）与出网节奏

1059 是**账号级**风控，不是单次请求失败。历史上它只被图片回填感知（`IMAGE_REFRESH_BLOCK_LIMIT`），
采集/下载/收藏/页面探测互不知情，于是回填刚躺下，探测线程照样打，账号被按在限流区。

- **冷却只有一个入口**：`backend/rate_limit_guard.py`。任何路径拿到 1059 调 `_note_rate_limit(source)`
  （`main.py` 包了一层写日志），档位 60→120→300→600 秒递增，连续成功 3 次衰减一档。
- **冷却与 `request_gate` 不能合并**：`request_gate` 的语义是「等不到就放行」，
  冷却必须能拦住请求，两者语义冲突。`request_gate` 继续只管最小间隔。
- **冷却只拦后台自动请求**：用户点按钮的动作传 `via_user=True` 直接放行，
  把人挂在 10 分钟冷却里毫无意义。
- **退避必须可中断**：`_fetch_topic_image_urls` 的等待走 `_wait_or_stop(should_stop=...)`，
  `retry_wait_seconds` 单次上限 30 秒。加长等待前先确认「停止任务」还能立刻生效。
- **单话题退避不叠加账号冷却**：两层叠加会让单张图等十几分钟，冷却的职责是让其它路径让路。
- **页面出网要缓存**：`get_group_info`（5 分钟）、`get_group_columns_summary`（10 分钟）走
  `_page_outbound_cache`；缓存只在内存，页面读路径**不写库**（1.43 GB 的库上写事务会被放大成秒级锁）。
- **1059 永不写 `blob_skip_at`**，只累计失败计数，见 1.2。
- **同时只跑 N 个后台出网任务**：`backend/outbound_queue.py` + `[runtime] max_platform_tasks`（默认 1）。
  名额在 `_spawn_task_worker` 里统一取、`finally` 释放；排队期间任务状态是 pending、消息写明在等什么，
  用户可随时停止。`_OUTBOUND_TASK_TYPES` 是白名单——**不要把 `scheduled_cycle` 放进去**，
  它自己会再派生子任务，限 1 时父子互等会死锁；导出类不出网也不要放。

### 1.10.1 「采集完成」不等于「全部入库」

- `complete_crawl_task` 必须看 `result['errors']`：>0 时消息追加「⚠️ N 条未入库，可重试」
  并置 `partial=True`，状态仍是 completed（不打断既有前端状态机）。
- `store_batch_data` 遇到 `succeeded=false` 返回 `errors=1` 并打日志；空 `topics`
  仍返回空统计（空页是合法的翻页结束，不能算错）。
- **爬取到就必须落库（闭环约定）**：
  - 评论分页半途失败（`fetch_all_comments_with_status` 返回 `complete=False`）时，已抓到的评论照常入库，同时写 `comment_fetch_pending` 待办并计 `comment_errors`；轻量同步即使 `comments_count` 不再增长也会按待办重试，抓全后清待办。`complete_crawl_task` 会把 `comment_errors`/`gap_skips` 写进 `partial` 与消息。
  - 轻量同步（`sync_existing_topic`）补齐 `likes_count/reading_count/readers_count/digested/sticky/title` 与标签；正文与点赞明细仍保留历史版本，不覆盖。
  - `show_comments` 内嵌的 `replied_comments` 会一并入库（含作者/被回复人）。
  - 文章正文：`articles.content` 存导出时抓到并回写的 Markdown，重导话题时保留不清空；导出优先复用已存正文。
  - 所有 REST 导入/刷新路径（单话题补采、刷新话题、占位图修复）都必须用 `import_topic_data(..., atomic=True)` 并检查返回值，失败回滚并报错，绝不能当成功返回。
  - 专栏采集：文章列表按 `end_time` 翻页（最多 50 页、按 topic_id 去重）；详情失败与列表失败计入 `details_failed`/`column_list_failures` 并在任务结果标 `partial`。
  - 精华采集走 `complete_crawl_task`，1059 登记统一账号冷却；文件列表收集存储失败时推进下一页并设连续失败上限（3 页），不得原地 `continue` 重取同一页。
- **收藏只缓存 ID，正文靠补采**：`platform_favorites` 不存正文（同步时逐条拉正文必被 1059）。
  `GET /api/groups/{id}/favorites/missing` 查缺失，`POST .../fetch-missing` 按采集节奏逐条补；
  不要在同步收藏的循环里加"顺手拉正文"。
- **收藏同步遇 1059 回 429，不回 502**：1059 是账号级风控不是服务端故障，回 502 会让前端
  当「后端挂了」、用户连点就连吃两个 502；首屏就撞冷却时也必须 429，不能返回「同步成功 0 条」
  （那看起来像平台收藏被清空）。两条路径都在写库之前拦下，文案带剩余冷却秒数与「本次未改动本地缓存」。
  回归 `tests/backend/test_favorites_sync_rate_limit.py`。
- 判断是否真的入库，看库里的行数与 `pending`，不看任务状态——见 1.1。

回归：`tests/backend/test_rate_limit_and_partial_failure.py`（8 项）、
`tests/backend/test_outbound_queue_and_favorites.py`（9 项）、
`tests/backend/test_topic_import_atomicity.py::test_store_batch_counts_platform_refusal_as_error`。

---

## 1.11 全文检索（FTS5 + 中文双字）

话题搜索原来是 `title LIKE '%kw%' OR q.text LIKE ... OR tk.text LIKE ...`（`topic_routes.py`
三处），`%kw%` 用不上索引，7692 条话题的单群库实测一次 34–39 ms，且随库增长线性变慢。

- **实现**：`backend/topic_search.py` + 虚拟表 `topic_search_fts(body)`，**rowid = topic_id**
  （删除走 rowid，不必扫 UNINDEXED 列）。
- **为什么自己切 bigram**：`unicode61` 把整段汉字当一个 token，搜「增长」匹配不到「业绩增长」；
  `trigram` 要求查询 ≥3 字符，而中文两字词（「复盘」「招聘」）最常见。索引侧与查询侧必须
  **用同一套切分**（`[\u4e00-\u9fff]+|[A-Za-z0-9_]{2,}`，汉字取相邻双字、英文取整词），
  任一侧改了都会静默搜不到——回归 `tests/backend/test_topic_search_fts.py` 锁的就是这条对称性。
- **单字查询返回 None**：调用方必须退回 LIKE。不要为了「增」这种单字查询去改索引结构。
- **写入时机**：`_import_topic_data_once` 在 RELEASE SAVEPOINT 之前调 `index_topic()`，
  与话题同一事务；索引失败只损失搜索速度，不能阻断导入。
- **老库要补索引**：`_init_database` 只建空表。补索引有两条路——数据中心「搜索索引」卡片的
  「重建」按钮（`POST /api/groups/{id}/search-index/rebuild`，任务类型
  `rebuild_search_index`，已加入 `_GROUP_EXCLUSIVE_TASK_TYPES` 与采集互斥），或
  `python scripts/rebuild_fts.py --all`。
- **`attempt to write a readonly database` 的真正原因是「当前进程对该目录没有写权限」，
  不是应用占用 WAL**（2026-12-15 实测纠正过一版错误归因）：WAL 库打开时要建 `-shm`，
  建不出来 SQLite 就把连接降级成只读，于是 `CREATE VIRTUAL TABLE` 报 readonly，而
  `BEGIN IMMEDIATE` 却成功——这个组合最容易被误判成「锁冲突」。取证方式：
  用同一台机器的 PowerShell 与 `.venv\Scripts\python.exe` 分别向该目录写文件，
  实测 PowerShell 成功、Python `PermissionError [Errno 13]`（ACL 里明明是 FullControl，
  所以别再往权限表上查）。安装版数据目录（`%APPDATA%\zsxq-crawler-desktop`）就会这样。
  这时 CLI 的可行做法是：把库复制到可写目录 → 重建 → `PRAGMA wal_checkpoint(TRUNCATE)`
  → 备份原位文件后回填（回填用 PowerShell 做，Python 写不进去）。
- `ensure_schema()` 返回 False 时，失败原文记在 `topic_search.LAST_SCHEMA_ERROR`，
  脚本与路由必须把它打出来——只看返回值分不清「没编译 FTS5」和「库只读」。
- **索引条数可能比话题数少 1–2 条**：正文只有 emoji / 标点的话题切不出 token，不写索引，
  属正常，别当成漏索引去「修」。
- **实测数据**（7692 条 / 1.39 GB）：重建 2.4 秒、索引 +31.8 MB（约 2%）；2 字查询 0–2 ms，
  同条件 LIKE 34–39 ms。索引只存 token，不是全文副本，所以体积远小于正文。
- 页面侧读连接（`readonly=True`）不建表、不写索引，只读 `topic_search_fts` 计数与 MATCH。

---

## 2. 改动与验证惯例

1. **先跑模块测试再跑全量**：
   ```powershell
   .\.venv\Scripts\python.exe scripts\run_module_tests.py -m image
   .\.venv\Scripts\python.exe -m pytest tests -q
   .\.venv\Scripts\python.exe -m ruff check backend tests scripts
   .\.venv\Scripts\python.exe scripts\static_check.py
   ```
2. **新增测试文件要登记两处**：`scripts/run_module_tests.py` 的模块清单、`docs/测试手册.md`
   的用例清单表；否则静态门禁/文档一致性检查会发现不了它。所有自动化用例统一放在仓库根
   `tests/` 下：`tests/backend/`（pytest 用例，`tests/conftest.py` 留在根）、`tests/frontend/`
   （`*.test.mjs`）、`tests/electron/` 与 `tests/scripts/`（`*.test.js`）、`tests/fixtures/`
   （Node 共用夹具 `test-fixtures.js`）。新增用例按被测对象放进对应子目录，不要再放回
   `frontend/`、`electron/` 或 `scripts/`。
3. **CI 是硬约束，不是建议**：`.github/workflows/ci.yml` 在 push/PR 时跑全量 pytest、ruff、
   mypy 基线对比、前端 tsc/node --test/eslint、Electron 测试与 `static_check.py`。
   本地能过、CI 过不了通常说明依赖没装全（尤其 `frontend/node_modules`）。
   CI 现在在 `.venv-ci` 里跑用例（系统 Python 的 user site 会让
   `test_env_isolation.py` 假红）；`--basetemp=.pytest_tmp/base` 的**父目录必须先存在**
   ——pytest 建 basetemp 不带 `parents`，干净检出上缺它会让 200 多个用例卡在 setup 报
   `FileNotFoundError [WinError 3]`，`tests/conftest.py` 的 `_ensure_basetemp_parent()`
   就是兜这个，别删。看不 CI 日志（无 token）时，pytest 步骤会把末尾 40 行写成 Check 注解，
   用 `.../check-runs/<job_id>/annotations` 就能读到失败断言。
   CI 的目标解释器是 **Python 3.12**（`env.PYTHON_VERSION`），本地 `.venv` 常是 3.13，
   两边 `pip install -e .` 解析到的依赖版本不同，mypy 条数可能差 1 条：requests 2.34+
   自带 `py.typed`，`params=dict[str, object]` 会被判 `arg-type`；2.32 无类型标注则不报。
   实测（`782be73`）本地 3.13 报 148、CI 3.12 报 149，唯一差异是
   `zsxq_interactive_crawler.py` 的 `Session.get(params=...)`。复现：
   `"C:\Program Files\Python312\python.exe" -m venv .venv-ci-local` → `pip install -e .`
   → `pip install mypy==2.4.1` → `scripts/static_check.py --only mypy --mypy`。
   遇到「CI 只多 1 条」先查依赖版本差异，不要动基线数字。
4. **mypy 基线是棘轮**：`scripts/static_check.py` 的 `MYPY_BASELINE_ERRORS` 只允许下调；
   新增类型错误要在当轮改掉，不能直接调高数字。
5. **真实链路验证优先于单测**：图片链路的通过标准是真实库里 `pending` 下降，
   且 `blob_skip_at` 只来自 1007/1011/missing，不来自 1059/网络错误。
6. **测试临时目录不要写系统 TEMP**：受限环境（沙箱/企业策略）下 `mkdtemp` 会直接失败。
   Python 侧用 pytest 的 `tmp_path`（`--basetemp=.pytest_tmp/base`），Node 侧用
   `tests/fixtures/test-fixtures.js` 的 `makeFixtureDir()`，需要显式覆盖时设 `ZSXQ_TEST_TMP`。
7. 导出行为（Markdown / ZIP / PDF / DOCX）是独立回归面，**不要为了图片链路改动它们的行为**。
   授权闸门只决定"能否导出"，不改变导出内容。
8. 编码：Windows 环境下 PowerShell 读中文先设
   `$OutputEncoding=[Console]::OutputEncoding=[System.Text.Encoding]::UTF8`，Python 设
   `PYTHONIOENCODING=utf-8`，否则输出乱码会被误当成内容损坏。
9. **`main.py` 拆分只按「自包含域」搬，不按文件行数搬**：一个域能搬走的前提是它只依赖
   独立模块（`runtime_state` / `config_writer` / `archive_utils` / 各业务模块）。已经搬走的：
   授权（`license_routes`，含 `require_export_license`）、设置
   （`settings_routes`，含 `/api/settings/crawler|downloader` 共 9 个路由）、图片文件缓存
   （`cache_routes`）、MCP（`mcp_routes`）、导出（`export_routes` 7 个路由 + `archive_utils`
   清单/打包层 + `validators` 参数校验）、爬虫单例与账号/Cookie 域（`crawler_registry`）、
   收藏（`favorites_routes` 7 个路由，注入 11 项）、导入（`import_routes` 7 个路由 + 包校验/
   解压/备份/报告整条链路，注入 3 项）、任务框架（`task_runtime`：任务生命周期/日志窗口/
   SSE 广播/后台登记/出网并发闸 23 个函数 + 7 个常量，注入 2 项）、统计域（`stats_routes`
   2 个路由：`/api/database/stats`、`DELETE /api/local-data/reset`，注入 3 项）、
   定时调度域（`schedule_routes` 4 个路由 + 定时轮次任务，注入 6 项；`ScheduleManager`
   单例仍由 main 的 lifespan 持有，通过注入的 `get_schedule_manager()` 晚绑定取）、
   通用出网/缓存/打开数据库工具（`crawl_helpers`：`async_requests_get`、`build_stealth_headers`、
   `_page_cache_get/_put` 与页面出网缓存、`_note_rate_limit`、`_apply_probe_gate`、`_runtime_settings`、
   `_open_local_topics_db`、`_open_local_files_db`、`_validate_public_https_url`、`_async_get_public_https`、
   `_download_markdown_response`，纯 import 无需注入）、
   专栏域（`columns_routes` 10 条路由 + 专栏采集任务/导出/摘要，只注入 2 项：
   `download_topic_archive_response`、`trigger_crawl_image_backfill`）、
   图片入库域（`image_routes` 43 个函数 + 6 组常量/状态：BLOB 入库回填、话题图片保存/删除/
   状态、`/api/proxy-image` 安全代理、7 条 `/api/images/*` 与 2 条话题图片路由，只注入 2 项：
   `fetch_home_groups`、`get_local_group_meta`）。
   **图片域的锁与 dict 必须跟着域一起搬**：`_topic_image_jobs` / `_topic_image_locks` /
   `_topic_image_generations` / `_auto_backfill_active` 及各自锁只能有一份，main 侧不得保留副本，
   否则「关开话题图片保存」的并发保护会分裂。main 的群话题列表要读运行中的保存状态时，
   走 `image_routes.active_topic_image_jobs(group_id)` 访问器，不要直接碰 dict。
   注入一律用**晚绑定 lambda**（`fetch_home_groups=lambda *a, **k: fetch_home_groups(*a, **k)`）：
   早绑定会让测试 patch `main.fetch_home_groups` 打不中）、
   话题域（`topic_routes` 15 条路由 + 20 个对象：话题列表/详情、md/pdf/docx 导出与 PDF 导出任务、
   刷新/补评论/删单帖/补采单帖、标签、群话题分页、清空话题库，只注入 2 项：
   `download_topic_archive_response`、`remove_sqlite_file`——这两个都是 main 侧其它路由
   （群导出、删除群）在用的共用函数，不能跟着搬；注入同样用晚绑定 lambda）。
   **搬移时先跑「域内外引用收敛」**：用 AST 取顶层对象与互相引用，把「只被域内引用」的闭包整体搬走，
   任何被域外调用点引用的名字停下来走 `configure()`。按此法 `main.py` 已从 12322 行降到 3290 行。
   文件域（`file_routes` 8 条路由 + 11 个对象：文件列表/采集/批量下载/单文件下载/状态/统计/清空，
   含 `FileDownloadRequest`、`run_file_download_task`、`run_single_file_download_task_with_info`，
   只注入 1 项 `remove_sqlite_file`——它与「删除群」「清空话题库」共用同一份清理逻辑）、
   账号域（`account_routes` 9 条路由 + 12 个对象：账号增删查、群-账号绑定、账号 self 读取与刷新；
   **零注入**——账号库/账号信息库/Cookie 解析/账号探测/错误码归一/1059 冷却全是独立模块，
   所以本模块没有 `configure()`，也就没有「忘装配」的风险）、
   采集/群列表域（`crawl_routes` 7 条路由 + 19 个对象：历史/全量/增量/按时间范围采集、
   `GET /api/groups`、`refresh_local_groups`、群体积统计，含 `run_crawl_historical_task`/
   `run_crawl_time_range_task`/`get_groups`，注入 7 项）。
   **共享缓存必须按对象身份注入**：`_group_storage_cache` 与 `_group_storage_cache_lock`
   留在 main（`_invalidate_group_storage_cache()` 原地清空它），`crawl_routes` 拿到的是**同一个
   dict 对象**，不是副本——各持一份会出现「清了一边、另一边仍命中旧值」。测试里若要替换这份缓存，
   必须把新 dict 同时挂到 `main` 与 `crawl_routes` 两个模块上，否则身份断裂、失效不生效
   （`tests/backend/test_group_list_cache.py::test_storage_sizes_cached_until_invalidated` 就是这么写的）。
   目录扫描 TTL / 群体积 TTL 两个常量随域搬进 `crawl_routes`（含 `os.environ` 覆盖，语义不变）、
   群详情域（`group_routes` 7 条路由 + 9 个对象：`{id}/info`、`meta`、`digests`、`digests/fetch`、
   `stats`、`gap-candidates`、`database-info`，含 `DigestFetchRequest`/`fetch_group_digests`(172 行)/
   `GROUP_INFO_CACHE_TTL_SECONDS`，注入 1 项 `get_local_group_meta`——本地群元信息被导入域、
   采集/群列表域共用，各持一份会出现两套口径）、
   任务与日志域（`task_api_routes` 11 条路由 + 11 个对象：`/api/overview/revision`、`/api/tasks`
   列表与详情、`/api/tasks/{id}/stop|pause|resume`、`/api/task-logs/history` GET/DELETE、
   `/api/tasks/{id}/logs`、`/api/tasks/{id}/stream`（SSE），含 `mark_image_backfill_stopped`
   ——它被「停止任务」调用，跟着停止入口一起走；**零注入**，任务表/日志窗口/SSE 连接表/租约
   全在 `runtime_state`，`task_runtime` 提供生命周期函数）。
   **两条图片薄路由不要搬进任务域**：`/api/groups/{id}/topics/{topic_id}/images/status` 与
   旧版 `/api/proxy/image` 已归位到 `image_routes`（它们只是图片域的转发壳，放进任务域会让
   图片能力和它的 HTTP 面分家）。
   群目录域（`group_catalog` 15 个对象 / **0 条路由** / 零注入：`LOCAL_OUTPUT_DIR`、
   `LOCAL_SCAN_LIMIT`、`_safe_listdir`、`_collect_numeric_dirs`、`scan_local_groups`、
   `_load_account_groups_meta_map`、`fetch_groups_from_api`、`_groups_fetch_cache` 及其锁、
   `clear_home_groups_cache`、`_lock_for_cookie`、`fetch_home_groups`、`_persist_group_meta_local`、
   `get_local_group_meta`，约 575 行）。它是**能力层不是路由层**：被采集/群列表域、图片域、
   导入域、群详情域、`crawler_registry` 共同注入，所以 main 只保留一条 6 名导入 +
   `configure()` 晚绑定 lambda。两个「看起来该跟着搬」的东西**不搬**：
   `_group_storage_cache` 与锁（按对象身份注入给 `crawl_routes`/`task_runtime`/`stats_routes`）、
   `_invalidate_group_storage_cache`（原地清空同一 dict）。模块自带的 `data_dir` 解析块
   （`packaged_path.get_data_dir()`，ImportError 回退仓库根）必须保留——`LOCAL_OUTPUT_DIR`
   在 import 期就要拼绝对路径，少了它 ruff 直接报 F821。
   配置域（`config_routes` 2 条路由 + 3 个对象：`/api/config` GET/POST，含 `ConfigModel`、
   `get_config`、`update_config`，约 110 行）**零注入**：`config_writer`（就地改字段）、
   `secret_store`（Cookie 落盘 DPAPI 加密）、`crawler_registry`（`is_configured` 判定 +
   `reset_crawler` 强制重载）、`zsxq_interactive_crawler.load_config` 全是独立模块。
   群维护域（`group_admin_routes` 2 条路由 + 3 个对象：`GET /api/groups/{id}/export`、
   `DELETE /api/groups/{id}`，含 `_delete_group_local_sync`，约 175 行），注入 4 项：
   `build_manifest`（**必须与 `export_routes` 共用 main 的 `_build_export_manifest`**，
   它带账号侧元信息；各写一份会让单群导出与全量导出的清单口径分叉）、`remove_sqlite_file`
   （与清空话题库/文件库共用）、`_group_storage_cache` 与锁（**按对象身份**，只删本群体积条目）。
   正文沿用 main 私有名，模块内用同名占位符承接，`configure()` 用 `globals().update()` 替换。
   **ruff --fix 会吃掉「只被测试 patch 的 re-export」**：第十三刀搬完 main 里 `_page_cache_put`/
   `get_cookie_for_group` 变成未使用导入被自动删除，`tests/backend/test_image_backfill_cookie_precheck.py`
   与 `test_rate_limit_and_partial_failure.py` 当场 AttributeError；第十四刀同一坑再犯一次：
   `task_logs`/`task_log_offsets`/`task_log_sequences`/`task_log_metadata`/`sse_connections`/
   `_log_absolute_range`/`pause_task`/`resume_task`/`read_task_log_file`/`get_data_revision`
   被 ruff 一次性删掉，`test_task_log_window.py`、`test_security_hardening.py`、
   `test_task_params_and_download_fixes.py` 共 10 条用例 AttributeError。**规律**：只要某个
   main 侧导入只被测试经 `main.X` 读取，ruff 一定判它未使用。搬完一刀先跑一遍受影响用例，
   把 `backend_main.X` 改成 `runtime_state.X` / `task_runtime.X` / `task_api_routes.X`
   等**实现模块**，别试图在 main 里补回 re-export（补了也会被下一轮 ruff 再删）。更隐蔽的是
   `image_cache_manager._group_cookie_provider()` 里的**函数内** `from .main import get_cookie_for_group`，
   mypy 报 `Module "backend.main" has no attribute ...` 且运行时同样炸——已改成直接
   `from .crawler_registry import get_cookie_for_group`。搬完任何一刀都要 grep 一遍
   `from .main import` / `import backend.main`（含函数内延迟导入），并跑
   `scripts/static_check.py --only mypy --mypy` 看基线是否被顶高。**第十五刀踩到第三种形态**：
   被吃掉的不只是「函数 re-export」，**模块级第三方导入**同样会被删——群目录域搬走后 main 再也
   用不到 `requests`，ruff 直接删掉 `import requests`，于是 `@patch("backend.main.requests.get")`
   （`test_image_refresh_errors.py` 10 处、`test_image_refresh_transient.py` 6 处）和
   `monkeypatch.setattr(backend_main.requests, ...)`（`test_security_hardening.py`）全部
   `AttributeError: module 'backend.main' has no attribute 'requests'`。修法与上面一致：把
   patch 目标改到实现模块（图片刷新 → `backend.image_routes.requests`，文章抓取 →
   `backend.crawl_helpers.requests`），不要在 main 补 `import requests`。
   **任务框架是其它域共同的骨架**：它搬走之后，统计/定时/专栏/图片这些「依赖任务五件套」
   的域才能直接 `from .task_runtime import create_task, update_task, ...`，不必再注入 7 个回调。
   任务序号 `task_counter` 的唯一真值在 `runtime_state`（`next_task_sequence()` /
   `reset_task_sequence()`）——两人各持一个模块级 int 会在「重置全部数据」后分裂出重复 task_id。
   搬走后 main 保留 `from .xxx_routes import router`
   + `app.include_router(...)`，路由总数由 `static_check.py` 的接口面检查兜住（120 条，
   少一条就 FAIL），所以拆完必须跑它。
   爬虫单例与账号/Cookie 域已整体搬到 `crawler_registry.py`（`crawler_instance` + `get_crawler`
   家族 + `get_primary_cookie`/`cookie_looks_valid`/`is_configured` + 账号探测缓存
   `build_account_group_detection` 等 + `heal_config_cookie`，约 640 行）。main 侧只保留
   **别名导入**，23 处调用点一行未改。
   **三处 main 侧能力用 `configure()` 注入，不要为此把整条链路搬走**：
   `export_routes.configure(spawn_task=..., build_manifest=...)`（后台协程登记 + 出网清单）；
   `settings_routes.configure(get_crawler_safe=...)`（常驻爬虫实例）；
   `crawler_registry.configure(fetch_home_groups=..., clear_home_groups_cache=...)`（账号探测要知道
   每个账号能访问哪些群，必须复用 main 那套 TTL 缓存 + 账号级 1059 冷却 + 出网闸门，不能在
   registry 里另写第二套平台请求）。注入前调用会抛 `RuntimeError`，装配漏配不会静默跑到空实现。
   **单例的写操作一定要走 registry**：`crawler_instance` 搬到新模块后，main 侧 `crawler_instance = None`
   只会改本地名字、registry 不知情。原三处已改成 `crawler_registry.reset_crawler()` 与
   `crawler_registry.get_crawler_instance()`；新增写点不要再直接赋值。
   拆分时**不要**让新模块 `import backend.main`：要么把共享逻辑下移到独立模块，要么
   依赖当作参数传入。测试侧同理：patch 目标必须指向实现所在模块（`crawler_registry`），
   打在 main 上会因为 main 只有别名而打空。
   **拆分已收口：main.py 停在 755 行，这就是它的地板**（`12322 → 755`，-93.9%，共 19 刀）。
   剩下的东西**不是「还没搬」，而是「本来就该留在装配层」**：`lifespan`（启动/关闭编排）、
   两条 HTTP 中间件（令牌校验、请求日志）、`/`+`/api/health`+`/api/shutdown` 三条入口、
   四个被 3 个以上域注入的共享能力（`remove_sqlite_file`、`close_runtime_handles`、
   `_ensure_no_active_tasks`、`_invalidate_group_storage_cache`）、`_build_export_manifest`
   与 `_download_topic_archive_response`（导出清单/话题 ZIP 响应构造），以及 15 个 `configure()`。
   把这些再搬出去 main 仍要保留转交（`configure()` 的入参就是它们），只是把函数体挪个位置，
   覆盖率、可读性、依赖方向都不会变好——**别为了行数继续拆**。
   以后**只在这两种情况下再开一刀**：① 某个能力被第 2 个域复用时（先下沉到独立模块，
   再让两边直接 import）；② 某段逻辑出现真实 bug 且改动面超出单域时（顺手连测试一起挪）。
   判断口径：新模块必须能说清「谁依赖它、为什么不能留在调用方」，说不清就别拆。
   **每刀收尾的自检清单（四道门禁之外，必须逐项过）**：① 路由集合对比——用 AST 抓
   `app./router.` 装饰器，比对拆前拆后的 `(method, path)` 集合，必须一模一样（实测
   120 路径 / 131 方法-路径对）；搬的是**能力层**（如 `group_catalog`、`crawl_helpers`、
   `crawler_registry`）时这一项自然为 0 差异，仍要跑一遍证明「没顺手带走路由」；
   搬走后 main 仍留 7 条路由（`/`、`/api/health`、`/api/shutdown` + 中间件），
   比 `static_check.py` 的 120 条少的部分全在各 `*_routes.py`，对账别只数 main；② 正文逐函数对比——把拆前 main 的每个顶层函数与拆后
   实现模块同名函数做归一化比对（`@app.`→`@router.`、去私有下划线前缀、剔掉为避开循环依赖
   新增的函数内 import），差异只允许「注入改名的调用点」；③ 运行时状态身份——`current_tasks`/
   `task_logs`/`_group_storage_cache`/`_local_groups_cache`/`file_downloader_instances` 必须
   `is` 同一对象；④ `configure()` 覆盖——每个模块的 `configure(` 定义都要在 main 里有对应调用
   （实测 14 对 14）；⑤ 文档同步——`AGENTS.md`、`CHANGELOG.md` 之外，`docs/开发指南.md`
   （模块表/路由出处/加端点示例/导出实现位置）、`docs/软件大纲.md`（main.py 职责）、
   `docs/维护手册.md`（常量位置）、`docs/测试手册.md`（用例归属）这四处**最容易漏**，
   第 5 至 14 刀就漏了一整轮，事后才补齐。
   **已知结构债（未修，别当 bug 重新发现）**：~~路由域反依赖 `image_routes`~~ 已解——第十八刀把
   `_topic_image_jobs`/`_topic_image_locks`/`_topic_image_generations`/`_topic_image_jobs_lock`
   与 `active_topic_image_jobs()` 下沉到 `backend/topic_image_state.py`，`image_routes` 改为
   `from .topic_image_state import ...` 拿同一批对象（写入权仍在它），`topic_routes` 直接读新模块。
   剩下的跨域依赖是**真实能力依赖**，算不上债：`crawl_routes`/`group_routes` 要
   `trigger_crawl_image_backfill`（采集完自动入库），`file_routes`/`topic_routes` 要
   `_clear_group_image_cache`/`_topic_image_bytes_resolver`。要彻底解耦只能把这些也下沉，
   收益不再明显——需要时先评估再动，别为了「零依赖」拆散图片域。
   **ffmpeg 残留：已评估，结论是「暂时不动」，别重复盘一遍**（v1.0.0 起视频不下载、不入库）：
   - **包内没有 ffmpeg，清理省不到体积**。`dist/win-unpacked/resources` 与已安装的
     `C:\Program Files\zsxq-crawler-desktop\resources` 下只有 `assets`/`backend`/`docs`，
     没有 `vendor`；`assets/vendor` 本地也是空的；`electron-builder.yml` 第 16 行
     `- '!assets/vendor/ffmpeg/**/*'` 还会把 vendor 挡在包外。149.8 MB 的 Setup 里不含它。
     「删 ffmpeg 缩安装包」这条路走不通，别再当优化项提。
   - `scripts/prepare-ffmpeg.js`（45 行）**不下载任何东西**：只把 `ZSXQ_FFMPEG_PATH` 指向的
     本地二进制校验 sha256 后复制进 `assets/vendor/ffmpeg/<os>-<arch>/`；没设该变量就打印一行
     提示后 `exit 0`。三个 `.bat`（`build.bat`/`build-offline.bat`/`build-portable.bat`）调它时
     也没设 `ZSXQ_REQUIRE_FFMPEG`，所以缺 ffmpeg 从不让打包失败。
   - 真正的死代码只有三块：`main._resolve_ffmpeg_path()`（9 行，唯一引用是
     `test_security_hardening.py::test_ffmpeg_path_requires_absolute_file`）、
     `electron/main.js` 的 `getVendoredFfmpegPath()` + PATH/`ZSXQ_FFMPEG_PATH` 注入（约 25 行，
     永远取不到路径后回退）、构建脚本里那几行注释。合计约 150 行。
   - **要做就成主题一起做**：删函数 + 删 `prepare-ffmpeg.js` 与三个 bat 的调用 + 拆 `main.js` 的
     注入与 840 行附近的关闭提示，并**真出一条包**确认后端能正常起（这几处恰好只能靠出包验证）。
     单独摘出来做，改的都是打包链最难本地验证的一段，不划算。
10. **版本号只有一个真值，别手写**：`package.json` 的 `version` 是人读真值，
    `backend/version.py` 的 `__version__` 是后端运行时真值（`main.py` 的 FastAPI 元数据与
    `GET /` 都从它取，v1.0.1 起不再硬编码）。两者必须相等，由
    `scripts/static_check.py --only version` 校验；该检查同时要求 `CHANGELOG.md` 有对应
    `## [x.y.z]` 段（或「未发布」段）且 `docs/*.md` 的「适用版本」一致。发版同步四处：
    `package.json`、`backend/version.py`、`CHANGELOG.md`、`docs/*.md`。
    **这四步连同打包、tag、Release 已固化成 `scripts/release.ps1`**（v1.1.0 起）：
    `pwsh -NoProfile -File scripts\release.ps1 -Version x.y.z`，先用 `-DryRun` 看一遍。
    它会挡掉三种常见错误：工作区不干净、新版本号不比当前大、CHANGELOG 的 `[未发布]`
    段是空的（发版前必须写清改了什么）。版本号改完立刻跑 `--only version`，
    不通过会自动 `git checkout` 回滚，不留半成品。它**不做安装验收**——装完仍要按
    `docs/打包指导.md` §8 手工过一遍。
11. **可调参数只有一处真值，副本由门禁兜住**。真值全在后端，前端常量与文档只是副本：
    - 采集/下载节奏：`CRAWL_SETTING_DEFAULTS` + `CRAWL_SETTING_LIMITS`（`backend/crawl_pacing.py`）
      ↔ `frontend/src/lib/crawl-defaults.ts` 的 `CRAWL_DEFAULTS` / `CRAWL_LIMITS`
    - 后台刷新与探测：`RUNTIME_SETTING_DEFAULTS` + `RUNTIME_SETTING_LIMITS`（`backend/runtime_settings.py`）
      ↔ `frontend/src/lib/api.ts` 的同名两个常量
    - 定时采集：`backend/schedule_routes.py` 的 `Field(ge=, le=)` 与 `default=`
      ↔ `frontend/src/lib/schedule-defaults.ts` 的 `SCHEDULE_LIMITS` ↔ `SchedulePanel.tsx` 的 `DEFAULT_SETTINGS`
    - 文档参数表（`docs/使用手册.md`、`docs/维护手册.md` §4）与应用内手册 `manual-content.ts` 是纯文本副本。

    `static_check.py --only defaults` 把这些副本逐项比对（当前 57 处），任一处漏改直接 FAIL
    并指出文件与正确值。改参数只需改后端常量 + 对应前端常量，再跑这一项确认文档是否需要跟。
    两条易踩的坑：① 下载的长休眠与采集**共用** `long_sleep_interval_*` 一个字段，下载面板
    的初值/兜底必须是 300–600，历史上这里写过 30–60 与 60–120 两套值，用户清空输入框保存
    就会把采集节奏改快；② 后端对越界值是**静默回退默认**（不报错），所以前端必须用
    `*_LIMITS` 给输入框设 min/max 并在保存前夹住，否则用户会看到「保存成功」但值没变。
    `GET /api/settings/crawler` 未初始化时的兜底也走 `CRAWL_SETTING_DEFAULTS`
    （历史上它另写了一份 2.0/5.0/15）。

---

## 3. 文件清单（图片入库链路）

| 文件 | 职责 / 本轮相关点 |
|------|------------------|
| `backend/main.py` | 应用装配与启动编排（755 行）：`lifespan`、`include_router` 与各域 `configure()`、两条 HTTP 中间件（令牌校验、请求日志）、仅剩的 7 条路由（`/`、`/api/health`、`/api/shutdown` 等），以及 `_download_topic_archive_response`/`remove_sqlite_file`/`_build_export_manifest`/`_group_storage_cache` 等仍被多域注入的共用能力 |
| `backend/topic_time_progress.py` | 采集「话题时间是否推进」的唯一口径（零注入）：`_get_latest_topic_time`（只读话题库取 `MAX(create_time)`）、`capture_topic_time_baseline`（开跑前写 `topic_time_before`）、`check_topic_time_progress`（收尾判推进/回退/空库并写任务日志）、`topic_time_reached_window`（是否进入当前时段）。采集域/定时域/任务框架都经 main 的 `configure()` 转交；改这里会同时影响「这次到底采到新话题没有」的告警与定时补跑判定 |
| `backend/config_routes.py` | 配置域 router（2 条路由 / 3 个对象）：`GET/POST /api/config`、`ConfigModel`；Cookie 落盘走 `secret_store.seal()`（DPAPI），改完配置 `crawler_registry.reset_crawler()` + `clear_account_detect_cache()` 强制重载。**零注入**，无 `configure()` |
| `backend/group_admin_routes.py` | 群维护域 router（2 条路由 / 3 个对象）：`GET /api/groups/{id}/export`（单群 ZIP，挂 `require_export_license`）、`DELETE /api/groups/{id}`（删本地库 + 目录 + 图片缓存，带组任务互斥与 revision 修订）。注入 4 项：`build_manifest`、`remove_sqlite_file`、`_group_storage_cache` + 锁 |
| `backend/group_catalog.py` | 群目录域（575 行 / 15 个对象 / **0 条路由** / 零注入）：本地群扫描 `scan_local_groups`（`LOCAL_OUTPUT_DIR`/`LOCAL_SCAN_LIMIT`/`_safe_listdir`/`_collect_numeric_dirs`）、平台群列表 `fetch_groups_from_api` + TTL 缓存/失败负缓存/按 Cookie 分锁、`fetch_home_groups`、`clear_home_groups_cache`、`get_local_group_meta`（读库 + 账号库回填）、`_persist_group_meta_local`、`_load_account_groups_meta_map`；自带 `data_dir` 解析块（`packaged_path.get_data_dir()`）。`_group_storage_cache` 与 `_invalidate_group_storage_cache` **故意留在 main**（按对象身份注入） |
| `backend/crawler_registry.py` | 爬虫单例 + Cookie 解析 + 账号探测缓存 + `config.toml` Cookie 自愈；出网层由 `configure(fetch_home_groups=..., clear_home_groups_cache=...)` 注入 |
| `backend/topic_image_state.py` | 话题级图片任务状态（唯一一份）：`_topic_image_jobs`/`_topic_image_locks`/`_topic_image_generations`/`_topic_image_jobs_lock` + 只读访问器 `active_topic_image_jobs(group_id)`。**写入权仍在 `image_routes`**（`set_topic_image_save`/关闭删除/代数递增），本模块只放状态与读接口，任何模块不得另建 dict |
| `backend/image_blob_store.py` | BLOB 入库与迁移：`store_image`、失败分类、话题计数/删除、`list_pending_images_recent`、`ensure_image_indexes` |
| `backend/image_cache_manager.py` | `download_image_bytes`（占位图 1734B/MD5 识别、20MB 上限） |
| `backend/zsxq_retry.py` | 1059 全局重试策略：`GLOBAL_API_MAX_RETRIES`、`retry_wait_seconds`、`should_retry_api_code` |
| `backend/image_backfill_progress.py` | 进度表状态机（running/completed/pending、续跑入队） |
| `backend/zsxq_database.py` | `import_topic_data(topic_data, atomic=)`（SAVEPOINT 原子入库） |
| `backend/zsxq_interactive_crawler.py` | `store_batch_data` 原子导入并统计 `errors` |
| `backend/crawl_pacing.py` | 采集节奏与 `auto_save_images` 默认值/严格布尔解析 |
| `backend/image_request_pool.py` | 代理下载独立执行器与失败负缓存（避免占满通用线程池） |
| `frontend/src/components/ImageGallery.tsx` | 图片墙：视口内加载、本地/网络分流限流、失败就地重试、修复入口 |
| `frontend/src/lib/image-load-queue.ts` | 图片加载闸门：本地优先、网络限流，保证本地 BLOB 不被排队 |
| `scripts/diagnostics/diag_image_progress.py` | 进度/签名/失败分布诊断（真实 schema：`blob_skip_at`/`blob_fail_count`/`original_url`） |
| `scripts/diagnostics/probe_pending_cursor.py` | 待入库游标不重不漏验证 |
| `scripts/diagnostics/probe_image_fetch.py` | 真实可下载且非占位图验证 |
| `scripts/diagnostics/diag_image_reachability.py` | 可达性统计（明明能下却没下的） |
| `tests/backend/test_image_pending_order.py` | 新话题优先、游标不重不漏 |
| `tests/backend/test_image_backfill_progress.py` | 进度表状态机、续跑、完成度口径 |
| `tests/backend/test_image_backfill_cookie_precheck.py` | Cookie 预检分级、失效即停 |
| `tests/backend/test_image_refresh_errors.py` | 1007/1011/网络/业务失败分类 |
| `tests/backend/test_image_refresh_transient.py` | 网络/5xx/429 退避重试、耗尽标 `transient` |
| `tests/backend/test_image_failure_counting.py` | 失败必计数、达阈值才跳过、重置可救回 |
| `tests/backend/test_image_save_policy.py` | 全局开关、代理不回填、来源、话题防重/删除/并发关闭 |
| `tests/backend/test_image_transient_failure.py` | 1059 等临时故障永不写 `blob_skip_at` |
| `tests/backend/test_topic_import_atomicity.py` | 话题原子入库、失败整体回滚并计 `errors` |
| `tests/backend/test_image_url_fallback.py` | URL 兜底与历史补齐 |
| `scripts/run_module_tests.py` | 模块 → 测试文件映射（新增测试必须登记） |
| `docs/测试手册.md` | 用例清单与第 4 节图片专项验证（T1–T4） |
| `backend/runtime_state.py` | 进程内任务/日志/SSE 状态容器与锁；新路由从这里 import，不要再加到 `main.py` |
| `backend/task_api_routes.py` | 任务与日志域 router + 实现（11 条路由 / 11 个对象）：`GET /api/overview/revision`、`GET /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/stop|pause|resume`、`GET|DELETE /api/task-logs/history`、`GET /api/tasks/{id}/logs`、`GET /api/tasks/{id}/stream`（SSE）+ `mark_image_backfill_stopped`；**零注入**（状态全部来自 `runtime_state`，生命周期函数来自 `task_runtime`），无 `configure()`。测试 patch 目标要打本模块 |
| `backend/archive_utils.py` | 归档包共用层：output 目录、zip 路径安全、群元信息合并（本地库/`group_meta.json`/平台账号）、`build_export_manifest`、`zip_directory_with_manifest`；账号侧元信息由调用方以 `account_meta_map` 注入，本模块不出网 |
| `backend/export_routes.py` | 导出域 router（`/api/export/all`、`/all/start`、`/groups/start`、`/progress`、`/all/progress`、`/download`、`/all/download`）+ 后台导出任务；`spawn_task`/`build_manifest` 由 `configure()` 注入 |
| `backend/validators.py` | 请求参数校验共用实现：`validate_group_id`、`validate_pagination` |
| `backend/license_routes.py` | 授权域 `APIRouter`（6 个端点）+ `require_export_license()` 导出闸门；main 与 export_routes 都从这里取同一个依赖 |
| `backend/config_writer.py` | `config.toml` 就地改字段（保留注释）：`upsert_toml_value`/`read_config_text`/`get_writable_config_path`；设置域与 main 共用 |
| `backend/favorites_routes.py` | 收藏域 router（本地收藏 ∪ 平台收藏缓存、缺失正文补采 7 个路由）；`configure()` 注入 11 项 main 侧能力 |
| `backend/import_routes.py` | 导入域 router（包校验/预览/确认/报告 7 个路由）+ 整条解压、备份、合并、报告链路；`configure()` 注入 `scan_local_groups`/`get_active_task_ids`/`_persist_group_meta_local`。**相关测试 patch 目标要打 `import_routes`，打 `main` 会打空** |
| `backend/task_runtime.py` | 任务框架：`create_task`/`update_task`/`stop_task`/`pause_task`/`resume_task`/`complete_crawl_task`/`add_task_log`/日志窗口与级别推断/SSE 广播片段/后台线程与协程登记/`_spawn_task_worker` 出网并发闸/组任务互斥。状态容器全部来自 `runtime_state`（同一批对象）；只注入 `check_topic_time_progress`、`invalidate_group_storage_cache`。**测试 patch 目标要打 `task_runtime`**（`update_task`、`log_task_event`、`TASK_LOG_MEMORY_LIMIT`、`MAX_RETAINED_FINISHED_TASKS`、`_infer_task_log_level`、`_release_group_task` 都在这里） |
| `backend/stats_routes.py` | 统计域 router（`GET /api/database/stats`、`DELETE /api/local-data/reset`）；任务/日志/群缓存状态全部取自 `runtime_state`（`_local_groups_cache` 的唯一真值已移到这里），只注入 `_ensure_no_active_tasks`/`_invalidate_group_storage_cache`/`close_runtime_handles` |
| `backend/schedule_routes.py` | 定时调度域 router（`/api/settings/schedule` GET/POST、`/api/schedule/run-now`、`/api/schedule/skip-current`）+ `run_scheduled_cycle_task`/`trigger_scheduled_cycle`；注入 `get_schedule_manager`（晚绑定 lambda 读 main 的 `_schedule_manager`）、`_topic_time_reached_window`、`capture_topic_time_baseline`、`check_topic_time_progress`、`scan_local_groups`、`trigger_crawl_image_backfill` |
| `backend/crawl_helpers.py` | 通用出网/缓存/打开数据库工具（第八刀 1/3 从 main 抽出）：`async_requests_get`、`build_stealth_headers`、页面出网缓存 `_page_cache_get/_put`/`clear_page_outbound_cache`、`_runtime_settings`/`_note_rate_limit`/`_apply_probe_gate`、`_open_local_topics_db`/`_open_local_files_db`、`_validate_public_https_url`/`_async_get_public_https`/`_download_markdown_response`；只依赖独立模块，不需要 configure 注入，main 与各路由域共用同一份缓存对象 |
| `backend/columns_routes.py` | 专栏域 router（10 条路由：列表/详情/评论/摘要/采集任务/导出/统计/删除）+ `_fetch_columns_task`/`_download_column_file`/`_hydrate_column_topic_detail`；注入 2 项 `download_topic_archive_response`、`trigger_crawl_image_backfill`，未装配即抛 `RuntimeError` |
| `backend/image_routes.py` | 图片入库域 router + 实现（43 个函数 / 6 组常量与状态）：`run_image_backfill_task`、`trigger_crawl_image_backfill`、`resume_incomplete_image_backfills`、话题图片状态/保存/删除、`/api/proxy-image` 安全代理、`/api/images/*`；`_topic_image_jobs`/`_topic_image_locks`/`_topic_image_generations`/`_auto_backfill_active` 的唯一份在这里，对 main 暴露 `active_topic_image_jobs(group_id)` 访问器；注入 2 项 `fetch_home_groups`、`get_local_group_meta`（晚绑定 lambda，保证测试 patch main 仍生效） |
| `backend/topic_routes.py` | 话题域 router + 实现（15 条路由 / 20 个对象）：话题列表 `GET /api/topics`、详情、`export-md`、`export-pdf`+`export-pdf-task`+`/api/pdf-exports/{id}/download`、`refresh`、`fetch-comments`、`DELETE` 单帖、`fetch-single`、标签两条、`GET/DELETE /api/groups/{id}/topics`、`POST /api/topics/clear/{id}`；含 `_build_export_document`/`_fetch_article_markdown`/`_resolve_pdf_topic_ids`/`run_pdf_export_task`/`TopicsPdfExportRequest`；注入 2 项 `download_topic_archive_response`、`remove_sqlite_file`（晚绑定 lambda） |
| `backend/file_routes.py` | 文件域 router + 实现（8 条路由 / 11 个对象）：`POST /api/files/collect`、`download`、`download-single`，`GET /api/files/status`、`check-local`、`stats/{group_id}`、`GET /api/files/{group_id}`、`POST /api/files/clear/{group_id}`；含 `FileDownloadRequest`、`run_file_download_task`、`run_single_file_download_task_with_info`；注入 1 项 `remove_sqlite_file`（与删除群/清空话题库共用，晚绑定 lambda）；下载并发闸 `file_downloader_instances` 仍取自 `runtime_state`，模块内不复制状态 |
| `backend/account_routes.py` | 账号域 router + 实现（9 条路由 / 12 个对象）：`/api/accounts` 增删查、`assign-account`、`GET /api/groups/{id}/account`、`/api/accounts/{id}/self` 与 `self/refresh`、`/api/groups/{id}/self` 与 `self/refresh`；含 `AccountCreateRequest`/`AssignGroupAccountRequest`/`_fetch_and_store_account_self`；**零注入**（依赖全在 `crawler_registry`/`accounts_sql_manager`/`account_info_db`），无 `configure()` |
| `backend/group_routes.py` | 群详情域 router + 实现（7 条路由 / 9 个对象）：`GET /api/groups/{id}/info`、`meta`、`digests`、`digests/fetch`、`stats`、`gap-candidates`、`database-info`；含 `DigestFetchRequest`、`fetch_group_digests`(172 行)、`GROUP_INFO_CACHE_TTL_SECONDS`；注入 1 项 `get_local_group_meta`（晚绑定 lambda）。平台出网仍走 `crawl_helpers` 页面缓存（群信息 5 分钟 TTL），读路径不写库 |
| `backend/crawl_routes.py` | 采集/群列表域 router + 实现（7 条路由 / 19 个对象）：`POST /api/crawl/{historical,all,incremental,latest-until-complete,range}/{group_id}`、`GET /api/groups`、`POST /api/local-groups/refresh`；含 `run_crawl_historical_task`/`run_crawl_time_range_task`/`get_groups`/`_group_storage_sizes_for`/两个 TTL 常量；注入 7 项（`_group_storage_cache` 与锁**按对象身份**、`_persist_group_meta_local`、`capture_topic_time_baseline`、`fetch_home_groups`、`get_local_group_meta`、`scan_local_groups`，函数类走晚绑定 lambda） |
| `backend/settings_routes.py` | 设置域 router（`/api/settings/crawl`、`/api/settings/runtime`、`/api/runtime/rate-limit`） |
| `backend/cache_routes.py` | 图片**文件缓存**统计与清理（`/api/cache/images/*`）；只影响浏览加速，不算入库 |
| `backend/mcp_routes.py` | MCP 图标与接入提示词（`/api/assets/mcp.svg`、`/api/mcp/prompt`） |
| `backend/license_routes.py` | 授权域 `APIRouter`（已从 main 拆出，6 个端点） |
| `backend/license_signing.py` | RSA-2048 PKCS#1 v1.5 签名/验签与密钥生成（纯标准库） |
| `backend/license_keys.py` | 激活码格式、公钥表、payload 解析与完整校验 |
| `backend/secret_store.py` | DPAPI 加解密、`config.toml` 明文迁移 |
| `scripts/issue_license.py` | 发行方签发工具（`genkey`/`issue`/`verify`/`keys`） |
| `.github/workflows/ci.yml` | CI 门禁：后端 pytest/ruff/mypy、前端 tsc/test/lint、Electron 测试、static_check |

---

## 4. 数据库字段速查（`images` 表，三库同构）

| 字段 | 含义 |
|------|------|
| `image_id` | 主键 |
| `topic_id` | 所属话题，老库可能缺列（此时无法判永久缺失） |
| `original_url` / `large_url` / `thumbnail_url` | 三级 URL，`COALESCE` 取第一个非空 |
| `image_data` | 真图 BLOB，非空即视为已入库 |
| `blob_skip_at` | 已判不可恢复，**永久跳过**；`retry-skipped` 清零 |
| `blob_fail_count` | 连续失败次数；**临时故障也会累加**，仅用于观测与熔断，不等于判死 |

迁移入口是 `migrate_images_columns(conn)`，幂等。