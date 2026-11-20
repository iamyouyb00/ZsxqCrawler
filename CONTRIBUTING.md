# 贡献指南

感谢你考虑为 ZsxqCrawler 做出贡献！本文档提供了参与项目开发指南。

---

## 行为准则

参与此项目即表示你同意遵守以下准则：

- 尊重所有贡献者
- 接受建设性的批评
- 关注对社区最有利的事情
- 对其他社区成员表现出同理心

## 如何贡献

### 报告 Bug

1. 先搜索现有的 Issues，避免重复报告
2. 使用 Bug 报告模板
3. 提供详细的复现步骤
4. 包含相关的日志和截图

### 提交功能建议

1. 先搜索现有的 Issues，避免重复建议
2. 描述功能的使用场景
3. 说明为什么这个功能有价值
4. 如果可能，提供实现思路

### 提交 Pull Request

1. Fork 项目仓库
2. 创建特性分支：`git checkout -b feature/your-feature-name`
3. 提交变更：`git commit -m 'feat: 描述你的变更'`
4. 推送到分支：`git push origin feature/your-feature-name`
5. 提交 Pull Request

## 开发环境搭建

```bash
# 克隆仓库
git clone https://github.com/2977094657/ZsxqCrawler.git
cd ZsxqCrawler

# 安装 Python 依赖
pip install uv
uv sync

# 安装前端依赖
cd frontend
npm install
cd ..

# 安装 Electron 依赖
npm install electron electron-builder --save-dev
```

## 代码规范

### Python

- 遵循 PEP 8 规范
- 使用类型注解
- 编写 Docstring
- 函数长度不超过 50 行

### TypeScript/React

- 使用函数组件和 Hooks
- 遵循 ESLint 规则
- 组件使用 PascalCase 命名
- 使用 TypeScript 类型

### Git 提交

```
<type>(<scope>): <subject>

type: feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert
scope: frontend|backend|electron|docs
subject: 简短描述
```

## 测试

在提交 PR 之前，请确保：

```bash
# Python 测试
python -m unittest discover -s tests -v

# Python 代码检查
python -m py_compile backend/*.py

# 前端代码检查
cd frontend
npm run lint
npx tsc --noEmit
```

## Pull Request 检查清单

- [ ] 代码符合项目规范
- [ ] 添加了必要的测试
- [ ] 更新了相关文档
- [ ] 本地测试通过
- [ ] 提交信息清晰明了
- [ ] 没有引入新的警告

## 文档

- 新功能需要更新相关文档
- Bug 修复需要在 CHANGELOG 中记录
- 架构变更需要更新架构设计文档

## 版本发布

项目维护者负责版本发布，发布流程：

1. 更新版本号
2. 更新 CHANGELOG
3. 创建 Git Tag
4. 执行打包
5. 在干净环境测试
6. 发布到 GitHub Releases

## 许可证

贡献代码即表示你同意将代码以 MIT 许可证发布。

## 联系方式

- 项目 Issues：https://github.com/2977094657/ZsxqCrawler/issues
- 交流群：QQ 群 1097431222
