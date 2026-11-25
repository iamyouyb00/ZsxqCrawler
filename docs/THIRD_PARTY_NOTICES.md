# 第三方组件许可声明

> 本文件随商业版安装包分发，用于声明本软件使用的开源组件及其许可信息。
> 本软件为商业闭源产品，但尊重并遵守所使用开源组件的许可要求。

---

## 1. 说明

本软件（以下简称"产品"）由知识星球数据采集器商业版及其依赖组件构成。产品中包含的第三方开源组件按其各自许可协议授权使用。本文件列出主要组件的许可类型与获取方式。

如本文件与组件自带的 LICENSE 文件存在差异，以组件官方发布文件为准。

---

## 2. 前端组件

| 组件 | 许可协议 |
|---|---|
| React / React DOM | MIT |
| Next.js | MIT |
| Radix UI 系列组件 | MIT |
| Tailwind CSS | MIT |
| Tailwind Merge | MIT |
| class-variance-authority | Apache-2.0 |
| clsx | MIT |
| lucide-react | ISC |
| sonner | MIT |
| yet-another-react-lightbox | MIT |
| @babel/runtime | MIT |
| TypeScript（开发工具） | Apache-2.0 |
| ESLint（开发工具） | MIT |

## 3. 传递依赖

| 组件 | 许可协议 | 备注 |
|---|---|---|
| sharp / libvips 原生模块 | LGPL-3.0-or-later | 以动态依赖形式保留，未修改源码 |

libvips 相关组件遵循 LGPL 许可。产品未修改其源码，保留其动态加载形态。如需获取对应源码，可访问 libvips 官方仓库。

## 4. 后端组件（Python）

| 组件 | 许可协议 |
|---|---|
| FastAPI | MIT |
| Uvicorn | BSD-3-Clause |
| Pydantic | MIT |
| Requests | Apache-2.0 |
| Loguru | MIT（以官方 LICENSE 为准） |
| Pillow | HPND / MIT-CMU |
| ReportLab | BSD 风格 |
| tomli | MIT |
| PyInstaller | GPLv2-or-later with special exception |

PyInstaller 的特别例外条款允许其打包的程序以任意许可分发，打包行为本身不要求被打包程序开源。

## 5. 桌面运行时

| 组件 | 许可协议 |
|---|---|
| Electron | MIT |
| Chromium | BSD 等组合许可 |
| Node.js | MIT 等组合许可 |
| NSIS | 安装包生成工具，不作为运行时库分发 |

---

## 6. 原始项目

本产品基于开源项目 ZsxqCrawler 开发，保留原项目 MIT 许可的版权与声明。

---

## 7. 许可文本获取

- 各开源组件完整许可文本可通过其官方项目仓库获取；
- 安装包内 `resources/docs/THIRD_PARTY_NOTICES.md` 提供本声明副本；
- 应用内「开源组件许可」页面提供在线查看入口。

---

## 8. 免责声明

本文件为工程侧整理，最终许可解释以各组件官方许可文本为准。如需完整法律确认，请在正式商业发行前交由法务复核。
