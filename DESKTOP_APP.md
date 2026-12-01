# ZsxqCrawler 桌面应用版

## 概述

ZsxqCrawler 桌面应用版基于 Electron + PyInstaller 打包。安装后无需单独安装 Python、Node.js，双击即可运行。

提供两种 Windows 分发形式：

| 形式 | 产物 | 特点 |
|------|------|------|
| 安装版 | `ZsxqCrawler-Setup-*.exe` | 有安装向导、桌面/开始菜单快捷方式、可卸载 |
| 绿色免安装版 | `ZsxqCrawler-*-portable.exe` | 单个 exe，双击即用，不写注册表，数据保存在 exe 同级目录 |

---

## 一、如何使用

### 1. 安装版（Windows）

1. 双击 `ZsxqCrawler-Setup-x.x.x.exe`
2. 默认装到 `C:\Program Files\知识星球数据采集器`（安装给所有用户，需要管理员授权；向导里可改目录）
3. 从桌面快捷方式或开始菜单启动
4. 首次启动会自动启动内置后端服务，并打开主窗口

数据**不随安装目录走**，始终保存在用户数据目录 `%APPDATA%\zsxq-crawler-desktop\`：

```
%APPDATA%\zsxq-crawler-desktop\
├── config.toml                 # 账号与采集参数配置（自动生成）
├── schedule.toml               # 定时采集+下载配置（在「定时采集」中保存后生成）
├── schedule_runs.json          # 定时采集次数与最近一周的采集日志（自动生成）
├── desktop-preferences.json    # 桌面偏好（开机自启等）
└── output\
    ├── databases\              # SQLite 数据库
    ├── logs\                   # 日志（含 imports\ 导入报告）
    ├── downloads\              # 下载的文件
    └── images\                 # 图片缓存（图片入库数据库后仍保留作兼容回退）
```

> 图片可入库到各群 SQLite 数据库的 `images` 表（见「图片入库」小节），大于 3MB 的图片会先做视觉无损压缩。

> `config.toml` 与 `schedule.toml` 相互独立：前者由「账号管理 / 采集下载设置」写入，后者只由「定时采集」写入，不会被对方覆盖。

> 装到 `C:\Program Files` **不会**让程序往受保护目录写数据；换安装目录、覆盖升级都不影响上面这份数据。卸载默认保留该目录（`deleteAppDataOnUninstall: false`）。

> **升级请注意**：旧版本曾把数据放在安装目录（如 `%LOCALAPPDATA%\Programs\zsxq-crawler-desktop\`）。新版本首次启动时 `migrateLegacyData()` 会把旧目录数据逐项复制到 `%APPDATA%\zsxq-crawler-desktop\`，旧目录保留作备份；升级前仍建议导出一次数据包。

### 2. 绿色免安装版（Windows）

1. 将 `ZsxqCrawler-x.x.x-portable.exe` 放到任意可写目录（如 `D:\Tools\ZsxqCrawler\`）
2. 双击运行，无需安装
3. 数据保存在 exe 同级目录：

```
D:\Tools\ZsxqCrawler\
├── ZsxqCrawler-x.x.x-portable.exe
├── config.toml          # 首次启动自动生成
├── schedule.toml        # 定时配置（保存定时设置后生成）
├── schedule_runs.json   # 定时采集次数与最近一周的采集日志
└── output\
    ├── databases\
    ├── logs\
    ├── downloads\
    └── images\
```

> 移动软件时，连同 `config.toml`、`schedule.toml`、`schedule_runs.json` 和 `output` 一起复制即可完成迁移。
> 不要放在 Program Files、系统盘根目录等需要管理员权限的位置。

### 3. 从菜单打开本地数据库目录

应用顶部有英文原生菜单栏（File / Edit / View / Window / Help）。点击 **File → Open Local Database Folder**（快捷键 `Ctrl+Shift+D`），会用系统文件管理器打开本地数据库目录：

- 安装版 / 绿色版：`exe 所在目录\output\databases\`
- 安装目录不可写回退时：`%APPDATA%\zsxq-crawler-desktop\output\databases\`
- 开发模式（`npm run dev`）：与安装版共用 `%APPDATA%\zsxq-crawler-desktop\output\databases\`

该目录按社群 ID 分文件夹存放 `zsxq_topics_<id>.db`、`zsxq_files_<id>.db`、`zsxq_columns_<id>.db` 等。菜单中的 Help → About 也会显示当前数据目录与数据库目录路径。

**开机自启**：在原生菜单 `File → Auto Start at Login` 或界面「授权与关于 → 系统集成」卡片勾选后，Windows/macOS 登录系统时自动启动应用；再次取消即关闭。Linux 不支持此选项。

两个入口共用同一份状态（`electron/auto-launch.js`）：用户意图存在 `<userData>/desktop-preferences.json` 的 `autoLaunch` 字段，系统注册项只是执行结果；每次启动按偏好把注册项重新对齐到**当前运行的程序**（portable 包注册 `PORTABLE_EXECUTABLE_FILE`），因此换版本、换目录不会出现「菜单勾着但系统里指向旧 exe」。开发模式与 `%TEMP%` 下的临时副本不写注册表，开关会置灰并给出原因。

### 4. 系统托盘

点击窗口的最小化按钮后，窗口会隐藏到桌面右下角的系统托盘，任务栏不再显示应用图标，适合后台长时间运行定时任务。

- **恢复窗口**：单击托盘图标，或右键托盘图标选择 `Show Window`；窗口恢复后任务栏图标一并恢复
- **退出应用**：右键托盘图标选择 `Quit`，或菜单 `File → Quit`
- 托盘图标使用应用图标，鼠标悬停显示应用名称

> 关闭窗口（右上角 ×）会直接退出应用，与「最小化到托盘」不同；如需后台运行请使用最小化。

### 5. 图片入库数据库

采集到的图片可保存到数据库，方便离线查看与迁移（图片列表查询不读取二进制，不影响速度）。

- **自动入库**：每次话题/专栏/定时采集完成后，会自动把新图片入库（同一群同时只跑一个入库任务）
- **手动补入库**：群详情页工具栏「图片入库」按钮可查看各库入库统计，并点「立即补入库」处理历史图片
- **按需回填**：通过本地缓存查看过的历史图片，也会顺带入库
- **压缩策略**：大于 3MB 的静态图片先转 WebP q90（视觉无损），压缩后仍超过 3MB、压缩失败或动图则原样保存；3MB 及以下不转码
- **展示逻辑**：前端优先读数据库图片，读取失败（旧数据未入库）自动回退本地缓存/在线代理
- **数据位置**：图片二进制随各群数据库存于 `output/databases/<群ID>/` 下的 `zsxq_topics_*.db`、`zsxq_files_*.db`、`zsxq_columns_*.db`
- **待入库索引**：`images` 表带一条部分索引 `idx_images_pending`，筛选条件与待入库查询完全一致，
  使「还剩多少张要入库」的统计从全表扫描（8040 张实测 19ms）降到 0.1ms 级；
  由 `migrate_images_columns()` 幂等创建，旧库下次打开时自动补上

### 6. 首次配置

1. 浏览器登录知识星球，按 F12 → Network，复制任意请求头里的 `Cookie`
2. 在应用内打开「账号管理」，粘贴 Cookie 并保存
3. 回到首页，选择要采集的星球
4. 选择采集模式（历史 / 增量 / 全量 / 时间范围）开始任务

### 7. macOS / Linux

- macOS：打开 `ZsxqCrawler-x.x.x.dmg`，拖入 Applications
- Linux：`chmod +x ZsxqCrawler-x.x.x.AppImage` 后双击运行

macOS/Linux 的数据目录同样由 Electron 的 `userData` 目录管理（macOS 为 `~/Library/Application Support/zsxq-crawler-desktop`）。

---

## 二、打包代码在哪

所有打包相关代码都在仓库中，位置如下：

| 路径 | 作用 |
|------|------|
| `electron/main.js` | Electron 主进程：启动后端、端口检测、静态文件服务、窗口管理、数据目录注入 |
| `electron/preload.js` | 预加载脚本：向页面暴露后端端口、数据目录等 IPC 接口 |
| `electron-builder.yml` | electron-builder 打包配置（NSIS 安装版 + portable 绿色版 + macOS/Linux，唯一配置来源） |
| `package.json` | 依赖与 npm 打包命令（`dev` / `build:win` / `dist:win:portable`） |
| `backend/zsxq-backend.spec` | PyInstaller 打包配置（后端 exe） |
| `backend/packaged_path.py` | 打包路径适配：程序目录与数据目录分离 |
| `scripts/build.bat` | Windows 一键打包（安装版 + 绿色版） |
| `scripts/build-portable.bat` | 只打 Windows 绿色免安装版 |
| `scripts/build-backend.bat` / `.sh` | 后端 PyInstaller 打包 |
| `scripts/build-frontend.sh` | 前端 Next.js 静态导出 |
| `scripts/build-all.sh` | macOS/Linux 一键打包 |
| `scripts/export_output_package.py` | 将现有 `output/` 打包为可导入 ZIP（复用后端导出逻辑） |
| `main.py` | 后端启动入口（支持 `--port` / `--host`） |
| `frontend/next.config.ts` | Next.js 静态导出配置（`output: "export"`） |

### 打包产物

执行打包后生成在 `dist/`：

```
dist/
├── ZsxqCrawler-Setup-1.0.0.exe        # 安装版
├── ZsxqCrawler-1.0.0-portable.exe     # 绿色免安装版
└── win-unpacked/                      # 未压缩目录（调试用）
```

后端中间产物：`backend/dist/zsxq-backend.exe`
前端中间产物：`frontend/out/`

### 打包命令

```bash
# 一次性安装依赖
npm install
cd frontend && npm install && cd ..

# Windows：安装版 + 绿色版
scripts\build.bat

# Windows：仅绿色免安装版
scripts\build-portable.bat

# macOS / Linux（当前平台）
bash scripts/build-all.sh

# 已经构建好后端和前端时，可只执行 Electron 打包
npx electron-builder --win --x64
npx electron-builder --win portable --x64
```

**打包前注意：**

- `backend/dist/zsxq-backend.exe` 与 `frontend/out/` 必须先生成
- 后端打包脚本使用 `.venv-build` 虚拟环境
- 图标可选：准备 `assets/icon.ico` 后，在 `electron-builder.yml` 中取消 `icon` 注释
- 未代码签名时，Windows SmartScreen 可能提示“未知发布者”，选择“仍要运行”

> 当前 `dist/ZsxqCrawler-1.0.0-portable.exe` 与 `dist/ZsxqCrawler-Setup-1.0.0.exe` 已在 Windows 11 上实际构建，并验证绿色版可启动、后端健康检查通过、前端可正常请求接口。

---

## 三、开发模式运行

```bash
# 终端 1：后端
uv run main.py

# 终端 2：前端
cd frontend
npm run dev

# 终端 3：Electron（加载 http://localhost:3060）
npm run dev
```

Electron 开发模式默认加载 `http://localhost:3060`；如果 Next dev server 未启动，会回退到 `frontend/out/` 的构建产物。

---

## 四、数据导入与导出

### 1. 应用内操作

**导出**（社群选择页点击「导出」按钮）：

| 模式 | 说明 | 产物命名 |
|------|------|----------|
| 全量导出 | 导出所有本地社群的数据 | `zsxq_output_<时间戳>.zip` |
| 单一导出 | 勾选一个或多个指定社群 | `zsxq_groups_<时间戳>.zip` |
| 单社群快捷导出 | 社群卡片上的导出按钮 | `zsxq_group_<groupId>_<时间戳>.zip` |

导出为后台任务，界面显示进度百分比，完成后自动下载。压缩统一使用程序内置的 `zipfile.ZIP_DEFLATED`，不调用外部压缩软件；`manifest.json` 中 `compression` 字段记录该标识。所选社群没有可导出的本地数据时不会生成空包。

**导入**（首次配置页或社群选择页点击「导入」）：

1. 点击「导入」后弹出系统文件选择窗口，选中 ZIP 文件
2. 应用读取包内 `manifest.json`，显示社群列表、数据大小和冲突检查结果
3. 对已存在的社群可选择冲突策略：**跳过 / 覆盖 / 合并**
4. 确认后后台执行导入，实时显示进度；完成后生成导入报告

导入前应停止正在运行的采集/下载任务。若存在活跃任务，导入接口返回 HTTP 409。导入结果按社群逐条记录（新增/合并/替换/跳过/失败及备份路径），可在「导入报告」中查看最近 50 次记录与明细。

### 2. 导入包格式

导入包必须是标准 ZIP（不能是 7z、RAR、分卷或加密 ZIP），且 `manifest.json` 必须位于压缩包**根目录**，不能多套一层文件夹。

全部数据包结构：

```text
zsxq_output_20261120_091500.zip
├── manifest.json                         # 必需，位于 ZIP 根目录
└── output/                               # 必须存在
    ├── databases/
    │   ├── 123456789/
    │   │   ├── group_meta.json
    │   │   ├── zsxq_topics_123456789.db
    │   │   ├── zsxq_files_123456789.db
    │   │   ├── zsxq_columns_123456789.db
    │   │   ├── downloads/
    │   │   ├── column_downloads/
    │   │   └── images/
    │   └── 987654321/
    │       └── ...
    └── logs/                             # 全部导出时存在的日志目录
```

单社群包结构：

```text
zsxq_group_123456789_20261120_091500.zip
├── manifest.json
└── output/
    └── databases/
        └── 123456789/
            ├── group_meta.json
            ├── zsxq_topics_123456789.db
            ├── downloads/
            └── ...
```

多选社群包（`zsxq_groups_<时间戳>.zip`）结构与全量包相同，但只包含所选社群的 `output/databases/<groupId>/` 目录。

关键规则：

| 路径 | 要求 |
|------|------|
| `manifest.json` | 必需，必须在 ZIP 根目录 |
| `output/` | `all_output` 与 `selected_groups` 包必须存在 |
| `output/databases/<groupId>/` | 社群数据实际位置；`<groupId>` 必须为纯数字 |
| `output/logs/` | 全部导出会包含，属于可选内容 |
| `zsxq_config.db` | 不允许打包，包含账号/配置数据库 |
| `*-wal`、`*-shm` | 不允许打包，属于 SQLite 临时文件 |

导入时应用会将 ZIP 中的相对路径原样写入当前数据目录。例如 `output/databases/123456789/...` 会写入 `<数据目录>/output/databases/123456789/...`。ZIP 内不能包含绝对路径、盘符或 `..` 路径。

### 3. manifest.json 格式

全部数据包示例（省略了可选的封面 Base64 字段）：

```json
{
  "manifest_version": 1,
  "app": "ZsxqCrawler",
  "export_type": "all_output",
  "exported_at": "2026-11-20T09:15:00+08:00",
  "source_root": "output",
  "compression": "internal:zipfile:ZIP_DEFLATED",
  "data_size_bytes": 1577484391,
  "groups_count": 1,
  "groups": [
    {
      "group_id": "123456789",
      "name": "示例星球",
      "type": "pay",
      "background_url": "https://images.zsxq.com/...",
      "owner": {
        "user_id": 10001,
        "name": "星主"
      },
      "statistics": {
        "members": { "count": 4590 },
        "topics": { "topics_count": 7567 },
        "files": { "count": 831 }
      },
      "members_count": 4590,
      "topics_count": 7567,
      "files_count": 831,
      "description": "",
      "join_time": "2025-10-10T22:36:16+08:00",
      "expiry_time": "2027-10-10T22:36:16+08:00",
      "last_active_time": "2026-08-01T08:38:51+08:00",
      "is_trial": false,
      "directory": "123456789",
      "size_bytes": 1561643172
    }
  ]
}
```

字段说明：

| 字段 | 必需 | 说明 |
|------|------|------|
| `manifest_version` | 否 | 当前为 `1` |
| `app` | 是 | 必须等于 `ZsxqCrawler` |
| `export_type` | 是 | `all_output`、`selected_groups`（多选取社群）或 `single_group` |
| `exported_at` | 否 | 导出时间，ISO 8601 格式 |
| `source_root` | 是 | 数据根目录；全部导出与多选导出为 `output`，单社群为 `output/databases/<groupId>` |
| `compression` | 否 | 压缩方式，应用导出为 `internal:zipfile:ZIP_DEFLATED` |
| `data_size_bytes` | 否 | 打包前数据总字节数 |
| `groups_count` | 否 | 社群数量 |
| `groups` | 是 | 社群数组；每项的 `group_id` 必须为纯数字 |
| `groups[].name` | 否 | 社群名称，缺少时显示为“本地群（ID）” |
| `groups[].statistics` | 否 | 成员、话题、文件统计，用于导入预览 |
| `groups[].size_bytes` | 否 | 单个社群占用空间 |
| `groups[].cover_image_data_url` | 否 | 封面 Base64，仅用于预览；实际导出可能包含 |

单社群包的 `export_type` 为 `single_group`，`source_root` 必须和 ZIP 中的实际目录一致，例如 `output/databases/123456789`。导入校验只要求 `manifest.json` 中的应用标识、导出类型、社群 ID 和目录结构有效；预览中的成员数、话题数、文件数会优先从包内的 SQLite 数据库重新统计。

### 4. 手工打包（开发/迁移用）

推荐使用仓库内脚本。它直接复用后端的导出函数，生成的包与应用内「全部导出」一致：

```powershell
.venv\Scripts\python.exe scripts\export_output_package.py

# 指定输出文件（已存在时需加 --force）
.venv\Scripts\python.exe scripts\export_output_package.py `
  --source output `
  --output dist\my_output_backup.zip `
  --force
```

脚本会：

1. 扫描 `output/databases/` 下的数字社群目录
2. 生成包含统计信息和封面预览的 `manifest.json`
3. 把数据写入 `output/`，自动排除 `zsxq_config.db`、`*-wal`、`*-shm`
4. 校验 ZIP 根目录、社群目录和排除项后输出到 `dist/zsxq_output_<时间戳>.zip`

输出文件不要放在待打包的 `output/` 目录内，脚本会拒绝这种递归打包。建议统一放在 `dist/`。

> 不建议用“右键 → 压缩”手工打包。这样很容易把 `output/` 多套一层目录，或漏掉根目录 `manifest.json`，导入时会被拒绝。

### 5. 导入后的账号与冲突处理

- 导入包不包含 Cookie、账号表或 `config.toml` / `schedule.toml`；新环境导入后仍需在「账号管理」中配置 Cookie，定时任务需单独设置
- 全部导出包也会包含 `output/logs/`，导入时会一并写入
- 社群已存在时无需手动删目录：在确认弹窗中选择「跳过 / 覆盖 / 合并」即可；「覆盖」会先备份原有社群数据
- 导入结果可在「导入报告」中查看：列表显示最近 50 次导入的时间、成功状态与统计，点开可看逐社群的处理结果、备份路径和错误明细
- 不要直接修改 ZIP 内的 SQLite 文件；导入前请确保应用已停止任务，避免数据库被占用或写入不完整

---

## 五、一键定时采集 + 下载

桌面版内置定时任务，可在每天的多个时间段内每隔随机几分钟自动采集并下载数据，适合无人值守地持续跟进星球更新。

**入口**：首页工具栏或群详情页顶部的「定时采集」按钮，点击打开设置弹窗。

**配置项**：

| 配置项 | 说明 |
|--------|------|
| 启用开关 | 打开后调度器立即生效，无需重启应用 |
| 每天的时间段 | 可添加多个 `HH:MM - HH:MM` 时段；支持跨午夜（如 `22:00 - 06:00`） |
| 随机间隔（分钟） | 每次触发后，在最小值与最大值之间随机取一个分钟数作为下次触发间隔 |
| 执行动作 | 可勾选「采集最新数据」「下载文件」，两者可同时启用 |
| 定时星球 | 选择要处理的星球；不选则处理全部本地星球 |
| 保留采集日志 | 开启后每次采集在弹窗打印一条日志（时间、时段、结果、明细），并统计今日/累计次数；关闭后不再新增日志 |

**状态与验证**：

- 设置弹窗实时显示：运行状态、当前所处时段、本时段进度、下次触发时间、今日采集次数、累计采集次数、上次触发时间
- 启用状态与采集统计会持久化，重启应用后自动恢复为「进行中」，无需再次手动启用
- 每个时段默认只采集一次（次数可在「每个时段采集次数」调整），采集后本时段停止，下个时段自动复位
- 修改配置点「保存设置」后立即生效；点「立即执行一次」可手动触发一轮用于验证
- 当前处于时段内时，可点「停止本时段（当日）」临时停止该时段的后续采集；此状态跨重启保留，次日新时段自动恢复采集
- 每轮定时任务在「任务状态」面板中以 `⏰ 定时采集+下载` 类型出现，可查看实时日志
- 开启「保留采集日志」时，弹窗内「采集日志」区按次打印日志，今日/累计次数与日志条数逐条对应；日志最多保留最近一周（且不超过 100 条），一周外记录自动清理
- 存在其他采集/下载任务时，定时触发会自动跳过，避免并发冲突

**配置存储**：配置保存在数据目录的 `schedule.toml`（见第一节路径），与 `config.toml` 相互独立；采集次数与日志保存在同目录的 `schedule_runs.json`。迁移/备份时请一并复制这些文件。

---

## 六、常见问题

**Q: 应用启动后白屏？**
A: 确认 `frontend/out/index.html` 存在；开发模式确认 `localhost:3060` 已启动。查看终端中 Electron 与后端日志。

**Q: 启动提示“后端服务启动超时”？**
A: 可能被杀毒软件拦截，或将 `zsxq-backend.exe` 隔离。添加信任后重试。日志位于数据目录的 `output/logs`。

**Q: 绿色版换电脑后数据没了？**
A: 绿色版数据在 exe 同级目录。迁移时需同时复制 `config.toml` 和 `output` 文件夹。

**Q: 之前用源码版采集的数据如何迁移到桌面版？**
A: 关闭应用后，把源码仓库根目录的 `config.toml`、`schedule.toml`（如有）和 `output/` 复制到桌面版数据目录（安装版与绿色版均为 exe 所在目录），再重新启动。账号信息和数据库都在 `output/databases/` 中，随 `output/` 一起复制即可。

**Q: 端口 8208 被占用？**
A: Electron 会自动从 8208 向后查找可用端口，无需手动处理。

**Q: 如何查看日志？**
A: 安装版与绿色版均为 exe 同级 `output\logs`（安装目录不可写回退时为 `%APPDATA%\zsxq-crawler-desktop\output\logs`）。导入报告单独存放在 `output\logs\imports\`。

**Q: 定时任务到点没有执行？**
A: 依次检查：① 启用开关是否打开、状态是否显示「运行中」；② 当前时间是否落在配置的时间段内（弹窗会显示「当前时段」）；③ 是否有其他采集/下载任务在运行（有活跃任务时会自动跳过）；④ 下次触发时间是否还在等待随机间隔内。可用「立即执行一次」验证配置是否正确。

**Q: 卸载会删除数据吗？**
A: 数据现在位于安装目录内，卸载或覆盖安装目录会删除数据，**卸载前请务必备份**（复制 `config.toml`、`schedule.toml`、`output\`，或用应用内导出）。若因安装目录不可写而回退到 `%APPDATA%`，该处数据不受安装版卸载影响。绿色版删除整个目录即删除数据。
