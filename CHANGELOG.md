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

### 变更
- 前端改为 Next.js 静态导出模式
- API 客户端支持打包模式动态获取后端端口
- 后端路径管理适配打包环境
- 日志路径适配打包环境
- 数据库路径管理适配打包环境

### 修复
- 端口自动检测避免冲突
- 后端启动参数支持自定义端口
- 修复打包后控制台 GBK 编码导致启动阶段 emoji 打印崩溃的问题
- 修复 Loguru 控制台 sink 在隐藏控制台/管道关闭时产生 OSError 噪声的问题
- 修复前端首个请求可能使用错误后端端口的竞态（改为 preload 同步注入端口）
- 修复关闭应用后 PyInstaller 子进程残留、端口未释放的问题
- 修复打包环境中导入数据、导出 zip、账号重置仍写入程序目录的问题
- 增加单实例锁，避免重复启动导致数据库并发写入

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
