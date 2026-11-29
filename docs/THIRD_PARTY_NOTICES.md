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

## 3. 构建期传递依赖（未随安装包分发）

`frontend/package-lock.json` 中存在以下许可类型的传递依赖，但它们仅用于构建/检查阶段，**不进入最终静态导出产物** `frontend/out`。已通过检查 `frontend/out` 全部文件确认：其中不含 `sharp*`、`libvips*`、`lightningcss*` 及任何 `*.node` 原生模块。

| 组件 | 许可协议 | 备注 |
|---|---|---|
| `@img/sharp-libvips-*`、`@img/sharp-wasm32`、`@img/sharp-win32-*` | LGPL-3.0-or-later | Next.js 可选图片优化依赖；本产品静态导出并配置 `images.unoptimized: true`，未使用该优化链路 |
| `lightningcss`（含各平台包） | MPL-2.0 | Tailwind CSS 构建期依赖 |
| `axe-core` | MPL-2.0 | Lint 工具传递依赖 |

本产品未修改上述组件源码，也未将其纳入分发产物。如后续启用 Next.js 图片优化导致这些组件进入产物，须重新评估 LGPL 的信息披露与动态链接义务，并更新本声明。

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
| python-docx | MIT |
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
- 安装包内随附以下声明文件（以实际打包配置为准）：
  - `resources/docs/THIRD_PARTY_NOTICES.md`：本声明副本；
  - `LICENSE.txt`：原始项目 MIT 许可全文；
  - `COMMERCIAL_LICENSE.txt`：商业版许可说明；
- 应用内「开源组件许可」页面提供在线查看入口。

---

## 8. 免责声明

本文件为工程侧整理，最终许可解释以各组件官方许可文本为准。如需完整法律确认，请在正式商业发行前交由法务复核。
