# Changelog

本文件记录项目的所有重要变更。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

---

## [未发布]

### 新增
- 桌面应用化改造（Electron + PyInstaller）
- 新增 Windows 绿色免安装版（portable target）
- 新增 `packaged_path.py` 打包路径适配模块，支持 `ZSXQ_DATA_DIR` 数据目录
- 新增 Electron 主进程 (`electron/main.js`) 与本地静态文件服务
- 新增 `DESKTOP_APP.md` 桌面应用用户文档
- 新增软件架构设计文档和需求规格说明书
- 新增 `scripts/export_output_package.py`，可将现有 `output/` 打包为带 `manifest.json` 的可导入 ZIP
- 补充导出/导入包格式、manifest 字段、手工打包和冲突处理文档
- **定时采集 + 下载**：新增 `backend/schedule_manager.py` 常驻调度器，可在每天的多个时间段内按随机分钟间隔自动采集并下载；支持跨午夜时间段、随机间隔最小/最大值、按星球选择、采集/下载动作勾选，配置独立存放于数据目录 `schedule.toml`
  - 首页与群详情页新增「定时采集」入口（设置弹窗）
  - 新增 `/api/settings/schedule`（读写配置）与 `/api/schedule/run-now`（立即执行一次）
  - 任务面板登记 `scheduled_cycle` 任务类型，可查看实时日志
- 导出支持「单一导出（可多选星球）」与「全量导出」两种模式，均改为后台任务 + 进度轮询 + 完成后自动下载
- 导入支持「跳过 / 覆盖 / 合并」三种冲突策略，并生成逐群组的导入报告（保留最近 50 次）
- 导入报告弹窗重构：列表/详情分区，详情以表格结构化展示逐群结果、备份路径与错误明细

### 变更
- 前端改为 Next.js 静态导出模式
- API 客户端支持打包模式动态获取后端端口（每次请求动态解析，避免旧端口竞态）
- 后端路径管理、日志路径、数据库路径适配打包环境
- **安装版数据目录改为 exe 所在安装目录**（与绿色版一致），不再使用 `%APPDATA%\zsxq-crawler-desktop`；安装目录不可写时自动回退到 userData
- 安装版升级时自动将旧 userData 数据复制到新目录（保留旧目录作为备份）
- 新增英文原生菜单栏（File / Edit / View / Window / Help），`File → Open Local Database Folder`（`Ctrl+Shift+D`）可用系统文件管理器打开本地数据库目录
- 导入改为 Electron 原生文件对话框（`select-import-file` IPC）+ 后端按本地路径读取（`/api/import/preview-path`、`/api/import/confirm-path`），避免 1GB+ 数据包经 HTTP 上传卡顿；网页环境保留上传方式作为回退
- 导出压缩统一使用内置 `zipfile.ZIP_DEFLATED`，manifest 增加 `compression` 标识，不依赖外部压缩软件
- 专栏设置项「缓存图片」更名为「下载图片」，后端兼容旧字段 `cacheImages`
- 统一导入/导出图标语义：导入向下箭头、导出向上箭头

### 修复
- 端口自动检测避免冲突
- 后端启动参数支持自定义端口
- 修复打包后控制台 GBK 编码导致启动阶段 emoji 打印崩溃的问题
- 修复 Loguru 控制台 sink 在隐藏控制台/管道关闭时产生 OSError 噪声的问题
- 修复前端首个请求可能使用错误后端端口的竞态（改为 preload 同步注入端口）
- 修复关闭应用后 PyInstaller 子进程残留、端口未释放的问题（同步 `taskkill /T /F` + 启动前清理残留进程）
- 修复打包环境中导入数据、导出 zip、账号重置仍写入程序目录的问题
- 增加单实例锁，避免重复启动导致数据库并发写入
- 修复多选星球导出生成空包的问题（目录剪枝误过滤祖先目录，导致包内只有 manifest）
- 修复导入解析器不识别 `selected_groups` 导出类型导致 400 的问题
- 修复大数据包在前端文件选择后无响应、无提示的问题
- 导入预览/失败改为持久错误展示，成功后自动刷新并打开导入报告

---

## [0.1.0] - 2026-10-16

### 新增
- 初始版本发布
- 支持话题历史爬取、全量爬取、增量爬取
- 支持文件批量下载
- 支持专栏文章采集
- 支持多账号管理
- 支持数据导入导出
- 支持任务管理和实时日志
- 支持 Markdown 导出
- 支持图片缓存
- 支持 MCP 数据分析接入

### 技术栈
- 后端：Python 3.8+ / FastAPI / SQLite
- 前端：Next.js 15 / React 18 / TypeScript / Tailwind CSS / shadcn/ui
- 桌面：Electron 30+ / PyInstaller 6+

---

## 版本规划

### v0.2.0（计划中）
- [ ] 系统托盘支持
- [ ] 自动更新功能
- [ ] 爬取速度统计图表
- [ ] 数据清理工具
- [ ] 多语言支持（i18n）

### v0.3.0（计划中）
- [ ] 插件系统
- [ ] 自定义导出模板
- [ ] 数据库加密
- [ ] 云存储备份

### v1.0.0（计划中）
- [ ] 稳定版本发布
- [ ] 完整测试覆盖
- [ ] 性能优化
- [ ] 用户文档完善
