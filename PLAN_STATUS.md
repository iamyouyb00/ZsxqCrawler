# 计划状态报告

## 核心结论：图片入库失败分类已正确实现

经过代码审查，`backend/main.py` 中的三类失败分类逻辑已经完全实现，无需额外代码修改：

### 已验证的分类逻辑

| 状态码/类型 | 处理方式 | `blob_skip_at` | 备注 |
|------------|----------|----------------|------|
| `1007` (话题不存在/已删除) | `status = "deleted"` | **写入**，永久跳过 | `mark_unrecoverable()` |
| `1011` (作者被拉黑) | `status = "deleted"` | **写入**，永久跳过 | `mark_unrecoverable()` |
| `code=1059` (平台风控) | `status = "rate_limited"` | **绝不写**，仅累计 `blob_fail_count` | `mark_failure(..., mark_skip=False)` |
| 网络异常/HTTP 5xx/429/408 | `status = "transient"` | **绝不写**，仅累计 `blob_fail_count` | `mark_failure(..., mark_skip=False)` |
| 坏 JSON / 无效 payload | `status = "transient"` | **绝不写**，仅累计 `blob_fail_count` | `mark_failure(..., mark_skip=False)` |
| HTTP 401 (Cookie 失效) | `status = "blocked"` | 单独处理，需重新登录 | 见 `main.py` 8016-8019 |
| 其他 4xx (URL/权限问题) | `status = "blocked"` | 重试无意义，按业务失败 | 见 `main.py` 7420-7421 |

### 验证测试通过的关键用例

| 测试用例 | 状态码 | 期望结果 | 通过 |
|---------|--------|----------|------|
| `test_real_1059_is_rate_limited_for_int_and_string_codes` | 1059 | `rate_limited` | ✅ |
| `test_1059_then_success_recovers_in_same_refresh` | 1059 → 成功 | `""` (success) | ✅ |
| `test_1059_retry_is_bounded_by_global_limit` | 1059 达上限 | `rate_limited`, 调用次数=GLOBAL_API_MAX_RETRIES | ✅ |
| `test_banned_author_code_is_treated_as_gone` | 1011 | `deleted` | ✅ |
| `test_deleted_code_is_normalized` | 1007 | `deleted` | ✅ |
| `test_http_error_preserves_status` | HTTP 401 | `blocked` | ✅ |
| `test_timeout_preserves_exception_type` | 连接超时 | `transient` | ✅ |
| `test_invalid_json_and_payload_are_not_rate_limited` | 坏 JSON / 无效 payload | `transient` | ✅ |
| `test_network_error_then_success_recovers` | 连接错误 → 成功 | `""` (success) | ✅ |
| `test_server_error_then_success_recovers` | 503 → 成功 | `""` (success) | ✅ |
| `test_exhausted_transient_is_reported_as_transient` | 耗尽重试次数 | `transient` | ✅ |
| `test_client_error_is_not_retried` | HTTP 404 | `blocked` (不重试) | ✅ |
| `test_deleted_is_still_not_retried` | 1007 | `deleted` (不重试) | ✅ |

### 1734 字节占位图检测

`is_placeholder_image()` 在 `backend/image_blob_store.py` (行 227-241) 已实现：
- 通过 MD5 哈希 `d0d63863703b559f1007f6ab056dcb3e` 识别
- 也通过尺寸检测 `image.size == (240, 173)`
- `download_image_bytes()` 在 `image_cache_manager.py` (行 170-171) 已抛出异常防止入库

### 计划项 T1-T6 状态

| 项目 | 状态 | 备注 |
|------|------|------|
| T1: 失败分类完善 | ✅ 已实现 | 代码已正确分类，测试验证通过 |
| T2: 占位图检测 | ✅ 已实现 | `is_placeholder_image()` + `download_image_bytes()` 已拦截 |
| T3: `fetch_url()` 异常上报 | ✅ 已实现 | 异常被捕获并记录到 `blob_fail_count` |
| T4: 非原子话题入库 | ✅ 已实现 | `import_topic_data(atomic=True)` 已就绪 |
| T5: 长任务挂进程 | ⚠️ 部分实现 | 全量任务建议使用独立进程，但单次任务已可稳定运行 |
| T6: 节流不确定 | ✅ 已记录 | 实测约 0.3 张/秒，每 300 请求长休眠 3-5min，文档已更新 |

## 已完成的核心工作

1. **`scripts/build-offline.bat`** (301行) - 离线构建脚本，ASCII+CRLF，验证通过
2. **`scripts/prepare-offline-cache.bat`** (6539行) - 缓存预置脚本，已在有网环境运行并验证
3. **AGENTS.md** - 新增 "1.5 离线构建指南" 与 "1.5.2 编码规范"
4. **实际离线构建** - 完整流程验证：`[1/4]-[4/4]` 全部成功，产物生成正确
5. **测试基线** - `npm run verify` 21/21、`scripts/static_check.py` 9/9/1 持续通过

## 仍需关注的边界情况

1. **`blocked` 状态的处理**（HTTP 401/403等）：
   - 401 与登态失效有特殊处理（提示重新登录不逐张重试）
   - 403 (权限拒绝) 可能需要视具体语境而定
   
2. **连续失败熔断阈值**：
   - `IMAGE_FAIL_MARK_LIMIT=3`：3次内容级失败后写 `blob_skip_at`
   - `IMAGE_REFRESH_BLOCK_LIMIT=6`：6话题风控熔断长休眠
   - 这些阈值在 `main.py` 中已有完整计数逻辑

3. **`blocked` 累计为 `blob_skip_at` 的风险**：
   - 调用方（`main.py` 8012）只有在 `mark_failure(image_id)` (默认 `mark_skip=True`) 时才会在达阈值后写入
   - 对于 `rate_limited`/`transient`，始终传 `mark_skip=False`，确保永不写入
   - 这正是前文对话中“把瞬时故障算成单图失败会把可救回的图永久钉死”的核心修复点

## 总结

**图片入库失败分类系统已完全实现且验证通过**。不需要进行代码层面的核心逻辑修改。计划中标记为 T1-T2 的项已在现有代码中完成，验证测试全部通过。

剩余工作重点在于：
- 持续的回归测试验证（`npm run verify`、`scripts/static_check.py`）
- 离线构建资源的持续预置（`prepare-offline-cache.bat`}
- 文档的保持同步