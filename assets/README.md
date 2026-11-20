# 应用资源文件

此目录存放桌面应用所需的资源文件。

## 需要准备的文件

### 图标文件

| 文件 | 用途 | 尺寸建议 |
|------|------|----------|
| `icon.ico` | Windows 应用图标 | 256x256 或 512x512 |
| `icon.icns` | macOS 应用图标 | 1024x1024 |
| `icon.png` | Linux 应用图标 | 512x512 |

### 安装程序资源（可选）

| 文件 | 用途 |
|------|------|
| `installer-header.png` | Windows 安装程序顶部横幅 |
| `installer-sidebar.png` | Windows 安装程序侧边栏 |

## 如何生成图标

### Windows (.ico)
使用 [Greenfish Icon Editor Pro](https://greenfishsoftware.org/gfie.php) 或在线工具 [ConvertICO](https://convertico.com/)

### macOS (.icns)
使用 [iconutil](https://developer.apple.com/documentation/xcode/creating-app-icons-for-macos) 命令行工具：
```bash
mkdir icon.iconset
# 放入不同尺寸的 png 文件
iconutil -c icns icon.iconset
```

### Linux (.png)
直接使用 512x512 的 PNG 图片即可。

## 注意

图标为可选项。未提供图标时，`electron-builder.yml` 中相关 `icon` 配置保持注释状态，打包会使用 Electron 默认图标，不会失败。准备好图标后，取消 `electron-builder.yml` 中对应的 `icon` 注释即可。
