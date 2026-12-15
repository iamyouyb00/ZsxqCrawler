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
git clone https://github.com/iamyouyb00/ZsxqCrawler.git
cd ZsxqCrawler
pip install uv && uv sync --group dev        # Python 依赖（含测试与静态检查）
cd frontend && npm install && cd .. && npm install
```

环境变量、虚拟环境隔离要求与调试技巧见 [docs/开发指南.md](docs/开发指南.md) 第 1 节，
**不要**另抄一份到别处，避免两处漂移。

## 代码规范

Python 遵循 PEP 8 + 类型注解 + docstring；TypeScript/React 用函数组件 + Hooks + ESLint；
提交信息用 `type(scope): subject`（`feat|fix|docs|refactor|test|build|ci|chore`，
scope 取 `frontend|backend|electron|docs`）。完整规则见
[docs/开发指南.md](docs/开发指南.md) 第 2 节与 [frontend/AGENTS.md](frontend/AGENTS.md)。

## 测试

提交 PR 前至少跑：

```bash
uv run pytest tests -q && uv run ruff check .
uv run python scripts/static_check.py        # 静态门禁（含文档链接、接口面、前端测试）
cd frontend && npm test && npm run typecheck && npm run lint && cd .. && npm test
```

改动类型与必跑项的对应关系见 [docs/测试手册.md](docs/测试手册.md) 第 9 节；
写/改/删用例的规则见同文件第 10 节。

## Pull Request 检查清单

- [ ] 代码符合项目规范
- [ ] 添加了必要的测试
- [ ] 更新了相关文档
- [ ] 本地测试通过
- [ ] 提交信息清晰明了
- [ ] 没有引入新的警告

## 文档

文档总索引见 [docs/README.md](docs/README.md)（谁该读哪份、改动要同步哪份）。
新功能需要更新的最小集合：

- 用户可见功能 → `frontend/src/lib/manual-content.ts`（应用内手册，唯一事实来源）
  并同步 `docs/使用手册.md` 的目录
- 架构、接口、扩展做法 → `docs/开发指南.md`；业务口径 → `docs/软件大纲.md`
- 运维、备份、排障 → `docs/维护手册.md`
- 测试用例清单 → `docs/测试手册.md` 第 6 节（条数变化要同步数字）
- 品牌、授权、许可 → `docs/商业与合规.md`
- Bug 修复需要在 `CHANGELOG.md` 中记录
- 法务文件 `docs/THIRD_PARTY_NOTICES.md`、`docs/COMMERCIAL_LICENSE.md` 随安装包分发，
  改动需谨慎并保持文件名不变（`electron-builder.yml` 按路径引用）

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

- 项目 Issues：https://github.com/iamyouyb00/ZsxqCrawler/issues
- 交流群：QQ 群 1097431222
