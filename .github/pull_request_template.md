## 改了什么

<!-- 一句话说明这个 PR 解决什么问题；关联 issue 用 "Closes #123"。 -->

## 影响面

- [ ] 用户可见行为 / 界面
- [ ] API 端点（新增 / 删除 / 改签名）
- [ ] 数据库表结构或迁移
- [ ] 打包 / 安装器 / Electron 主进程
- [ ] 仅内部重构（行为不变）

## 验证

<!-- 贴关键输出，不要只写「已测试」。 -->

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q --basetemp=.pytest_tmp/base
.\.venv\Scripts\python.exe -m ruff check backend tests scripts
.\.venv\Scripts\python.exe scripts\static_check.py
```

- pytest：__ passed
- static_check：__ 通过 / __ 失败
- 其它（前端 `node --test`、Electron 测试、真实链路）：

## 文档同步

- [ ] 用户可见改动已同步 `frontend/src/lib/manual-content.ts` 与 `CHANGELOG.md`
- [ ] 新增/删除端点已同步 `docs/开发指南.md` §5 与 `frontend/src/lib/api.ts`
- [ ] 表结构改动已同步 [`docs/数据字典.md`](../docs/数据字典.md)
- [ ] 新增测试文件已登记 `scripts/run_module_tests.py` 与 [`docs/测试手册.md`](../docs/测试手册.md) §6
- [ ] 涉及安全边界（令牌 / CSP / URL 校验 / 凭据加密）已更新 [`SECURITY.md`](../SECURITY.md)

> 不需要同步的项请勾掉并在下面一行说明原因。

## 风险与回滚

<!-- 这个改动最坏会怎样？出问题怎么退回去？（数据迁移、安装包兼容性尤其要写） -->