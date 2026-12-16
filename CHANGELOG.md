# Changelog

本文件记录项目的所有重要变更。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

---

## [未发布]

- **闭环修复：爬取数据必须可靠落库**：
  - 单话题补采 / 刷新话题 / 占位图修复改用 `import_topic_data(..., atomic=True)` 并检查返回值，失败回滚并报错，不再把写入失败当成功；刷新话题改为完整导入（不再只更新统计计数）。
  - 评论分页半途失败不再静默当成功：新增 `comment_fetch_pending` 待办表，记 `comment_errors`，下一轮轻量同步即使评论数不再增长也会继续补采，抓全后清待办；`show_comments` 内嵌 `replied_comments` 一并入库。
  - 轻量同步补齐点赞/阅读/`digested`/`sticky`/标题/标签，正文仍保留历史版本；刷新记录 `comment_errors` 并计入 `partial` 提示。
  - 精华采集累计入库错误并走 `complete_crawl_task`（不再无条件 completed），1059 登记账号级冷却并让路。
  - 专栏采集文章列表支持翻页（`end_time`，最多 50 页去重），详情/列表失败计入任务结果并提示；修复「详情失败直接 continue 仍显示完成」。
  - 文件列表收集修复存储失败不推进游标导致无限重取同一页的问题（连续 3 页失败中止并提示）。
  - 专栏评论接口补分页拉取（原只取前 30 条），写入数据库失败改为返回 500 不再静默成功；专栏详情入库同步展开 `show_comments` 内嵌 `replied_comments`。
  - 缺失收藏补采任务：成功响应后 `mark_success()`；累计 `comment_errors` 并写入任务结果，评论未抓全时日志提示下轮补采而不是只报「已入库」。
  - 专栏采集接入账号级 1059 冷却：文章列表/详情命中 1059 时登记统一冷却并在重试前等待（可被停止打断），成功后 `mark_success()`。
  - 文件下载任务收尾改为汇总「列表收集失败次数 + 下载失败个数」，有失败时标 `partial` 并在完成消息提示（下载器记录 `last_collect_errors`，收集网络/存储失败都会累计）；精华采集非 1059 的失败页也计入 `errors`。
  - 专栏采集文件/图片下载失败计入任务结果并提示；占位图修复任务收尾附带链接刷新成功/失败数，失败时标 `partial`。
  - 文章正文导出成功后回写 `articles.content`（重导不清空，导出优先复用）；按时间范围采集遇到缺失/无法解析的 `create_time` 不再静默丢弃；历史采集跳过时间段与最新采集中断都在日志/任务结果中明确提示。
  - 文件库导入补齐问答类话题：新增 `questions`/`answers` 表并解析 `question`/`answer` 的正文、提问人/答主、图片与附件；`import_file_response` 的 `stats["users"]` 改为真实统计本次导入触达的去重用户数（此前恒为 0）；文件库 `insert_comments` 也展开 `replied_comments` 嵌套回复并按实际写入条数计入 `stats["comments"]`。
  - 专栏库详情入库补齐问答媒体：`question`/`answer` 的作者、图片、附件此前只留在 `raw_json`，现写入 `topic_owners`（`owner_type=question/answer`）、`images`（新增并迁移 `owner_type` 列）与 `files`。
  - 手动补评论接口 `fetch_more_comments` 抓取/写库异常时也调用 `mark_comment_fetch_pending` 落待办（返回 `complete: false`），避免评论数已与平台一致时自动同步不再触发补采。
  - 刷新话题 `refresh_topic`：补抓评论异常时也登记 `comment_fetch_pending` 并返回 `comments_complete: false`；刷新话题/单话题补采命中 1059 时登记账号级冷却（单话题补采返回 429）。
  - 嵌套评论递归展开：话题库 `_import_comments` / `import_additional_comments`、专栏库 `insert_topic_detail` / `import_comments` 均支持多层 `replied_comments`，并兼容回复只有 `reply_comment_id` 时回填 `parent_comment_id`；话题库 `_import_all_users` 同步递归导入多层回复的作者/被回复人，避免评论作者查不到用户信息。
  - 专栏库评论图片落库：`_insert_comment` 把 `comment.images` 写入 `images`（`owner_type=comment`、`comment_id` 关联评论），补上 `get_topic_comments` 按 `comment_id` 查图却从未写入的缺口。
- 文件库评论图片落库：`images` 表新增并迁移 `comment_id` 列，`insert_comments` 展开评论时写入 `comment.images`；`get_database_stats` 补上 `questions`/`answers` 计数（旧库启动时自动补列；升级后新导入/重导的评论图片会写入，历史评论图片仍只存在 raw_json 中，需重导补齐）。
  - 话题库 `_import_comments` 自身同步写入评论作者/被回复人到 `users`：轻量同步 `sync_existing_topic`、刷新等入口不会先跑 `_import_all_users`，此前新评论作者会缺失用户名。
  - 删除单个话题时同步清理 `comment_fetch_pending` 待办与 FTS 搜索索引（新增 `topic_search.remove_topic`），避免已删话题残留索引/待办。
  - 缺失收藏补采任务命中 1059 计入 `rate_limited` 并写入任务结果，`complete_crawl_task` 据此标记 `partial` 并提示未完成条数（不再当全部成功）。
  - 专栏评论接口命中 1059 登记账号级冷却并返回 429；评论返回/入库统一递归展开多层 `replied_comments`，`total` 按整棵评论树计数。
  - 专栏正文图片查询过滤 `comment_id` 与 `owner_type`，问答/评论图片不再混入正文图库导致重复展示与导出。
  - 删除单个话题成功后调用 `bump_data_revision()`，概览页统计及时刷新。
  - 账号 self 刷新区分 1059（429 + 剩余冷却秒数）与普通抓取/解析失败（502）；新建账号后台预热静默降级。
  - 轻量同步补齐 `tourist_likes_count`/`rewards_count`/`annotation` 与 `user_specific` 的 liked/subscribed，字段缺失时保留旧值。
  - 文件库导入 `stats["images"]` 纳入评论图片；重导解决方案改为按 `(topic_id, task_id)` 更新并清理旧 `solution_files`，避免孤儿行。
  - 专栏采集在开启图片缓存/文件下载时覆盖 question/answer 图片、评论树图片（多层回复）、问答附件与语音文件，不再只处理 talk 字段；按 image_id/file_id 去重。
  - 账号 self 刷新对非 200 但响应体带 1059 的情况同样识别为风控（429 + 冷却秒数），不会被 `raise_for_status()` 吞成 502。
  - 文件库解决方案重导清理历史重复方案与旧 `solution_files`，避免孤儿行。
  - 专栏评论分页中途遇到 1059/请求失败/解析失败时，先把已获取的评论页规范化落库再返回错误，不丢掉已抓到的数据。
  - 爬虫评论接口 `fetch_comments_safe`、话题列表 `fetch_topics_safe`、文件下载器获取文件列表/下载链接以及专栏文件下载 URL 命中 1059 时，统一登记账号级冷却（`rate_limit_guard.mark_1059`），避免其它后台任务继续顶着风控请求；专栏文件下载重试前也等待账号冷却。
  - 爬虫评论/话题列表成功响应与文件下载器成功响应调用 `rate_limit_guard.mark_success()`，让连续成功正确衰减 1059 冷却档位（此前只登记命中不登记成功）。
  - 专栏采集获取专栏目录接口命中 1059 时同样登记账号冷却并在重试前等待冷却结束，成功响应调用 `mark_success()`；补齐此前仅文章列表/详情/评论/文件 URL 登记而目录接口遗漏的缺口。
  - 修复评论详情读取时孤儿回复被吞掉：父评论已删除或分页截断时，子评论原本只挂在 `all_comments` 里却不会出现在顶层结果中；话题库 `get_topic_detail` 与专栏库 `get_topic_comments` 现在把缺失父评论的回复提升为顶层展示。
  - 修复文件库嵌套评论丢失父级关系：`insert_comments` 展开 `replied_comments` 时子回复未补 `parent_comment_id`，多层回复全部变成顶层评论；现在按父评论 ID 补齐后再入队，与话题库/专栏库保持一致。
  - 文件列表收集任务部分失败可见：`collect_files` 路由原先忽略 `last_collect_errors`，翻页失败后仍报「文件列表收集完成」；现在写入 `partial/errors/collect_errors` 并在消息中提示收集失败次数，与下载任务口径一致。
  - 爬虫 1059 重试前等待账号冷却：`fetch_comments_safe` 与 `fetch_topics_safe` 命中 1059 原本只按 1–30 秒短退避重试，会在账号冷却期内继续请求；现在新增 `_wait_rate_limit_cooldown()`，按 `rate_limit_guard.wait_seconds()` 分段可中断等待，任务停止时立即退出。
  - 文件下载器 1059 重试前等待账号冷却：`get_file_list` / `get_download_url` 命中 1059 后原本只固定睡 15–30 秒就重试；现在重试前新增 `_wait_rate_limit_cooldown()` 按账号冷却剩余时间分段等待，任务停止时立即返回 None。
  - 精华主题采集 1059 重试前等待账号冷却：页内重试命中 1059 原先只睡 15–75 秒就重试；现在调用 `rate_limit_guard.sleep_until_ready(should_stop=...)` 等冷却结束，被停止时立即退出。
  - 1059 冷却等待统一收口：爬虫与文件下载器改用 `rate_limit_guard.sleep_until_ready(should_stop=...)`，一次等待只记一条日志（不再每秒刷屏）；`sleep_until_ready` 先检查停止标志再看剩余冷却，已停止任务不会因为冷却刚好过期而继续发请求。
  - 首次请求前置冷却检查：爬虫评论/话题列表与文件下载器文件列表/下载链接在每次请求前调用 `should_defer(via_user=...)`；后台任务默认等待冷却，用户手动动作（话题刷新/补评论/单文件下载）传 `via_user=True`，命中 1059 登记全局冷却后立即 `RateLimitExceeded` 返回，不再趁冷却期反复重试；手动补评论返回 `rate_limited` 与剩余秒数，单文件下载任务明确提示限流。
  - 下载/专栏停止不再误计失败：文件下载器新增 `FileDownloadStopped` 专用异常，批量下载遇到停止不再把文件写成 `failed` 或累计 `files_failed`；专栏任务新增 `ColumnTaskStopped`，文件/列表/详情/目录任一步被停止都统一收尾为 `cancelled`，`update_crawl_log(status='cancelled')` 写入 `end_time`，不记录「采集完成」、不触发图片回填、仍关闭数据库。
  - 测试临时目录统一迁移：新增 `tests/tmp_utils.py` 的 `temporary_directory()`，9 个后端测试文件共 30 处直接使用系统 TEMP 改为走 `ZSXQ_TEST_TMP` → 会话根目录 → 仓库 `.pytest_tmp/base`（conftest 也把仓库目录提前到系统 TEMP 之前），避免受限环境写入系统临时目录。
  - 手动评论翻页中途命中 1059 不再丢弃已抓页：新增 `CommentFetchRateLimited`（继承 `RateLimitExceeded`，携带 `partial_comments` 与 `remaining_seconds`）；`refresh_topic` / `fetch_more_comments` / `fetch_single_topic` 先以 SAVEPOINT 落库前几页并写评论待办，写入失败回滚保存点后单独兜底写待办，返回真实保存条数、失败原因与剩余等待秒数（不再虚报已保存或待办已记）；后台 `via_user=False` 路径不变。
  - 轻量同步字段缺失不再覆盖旧值：`sync_existing_topic` 改为按 payload 字段存在且非 `None` 动态拼接 UPDATE，缺失字段保留库内旧值，显式 `0` / `False` 正常清零或取消标记（含 `comments_count` 缺失时 `comments_grew` 仍正确）。
  - 精华主题采集失败统计修正：每页失败只计一次 `errors` / `failed_pages`，非 1059 业务失败不再双计；请求异常重试耗尽明确记「连续 5 次请求异常」不再误报风控；1059 重试耗尽等待 4 次后停止且只计一次，重试中途成功不再误记失败页；非 JSON 对象响应按单次业务失败处理并停止翻页。
  - 新增回归 `tests/backend/test_persistence_closed_loop.py`（66 项）。
- **收藏策略调整（同步只增不减 + 桌面端可取消收藏）**：`replace_platform_favorites()` 改为永不删除，
  之前从网页同步的收藏即使网页端取消收藏、原帖被删除或收藏被清空，本地继续保留；同步只做增量
  upsert（`removed` 恒 0，`complete/guarded` 仅保留兼容）。桌面端星标按钮对「本地收藏 ∪ 平台收藏」
  统一生效：点击取消收藏会同时删除 `topic_favorites` 与 `platform_favorites`，并写入新表
  `favorite_removals` 黑名单，后续同步跳过这些话题不会重新加回；再次手动收藏会清除黑名单。
  前端同步提示与按钮文案改为「取消收藏（仅本地移除，不影响网页端）」。回归
  `tests/backend/test_favorites_sync_guard.py`（7 项）与 `tests/backend/test_favorites_union.py`（9 项）。
- **测试目录集中整理**：全部自动化用例统一收口到仓库根 `tests/` 下，按被测对象划分为
  `tests/backend/`（原 `tests/test_*.py`，52 个）、`tests/frontend/`（原 `frontend/tests/*.test.mjs`，9 个）、
  `tests/electron/`（原 `electron/*.test.js`，3 个）、`tests/scripts/`（原 `scripts/*.test.js`，3 个）、
  `tests/fixtures/`（原 `scripts/test-fixtures.js`）；`tests/conftest.py` 留在根上继续覆盖全部 pytest 用例。
  同步改依赖路径：`scripts/run_module_tests.py`（指向 `tests/backend/`）、`scripts/static_check.py`
  （Node 用例与语法检查指向新目录）、`package.json`（`npm test` → `tests/electron` + `tests/scripts`）、
  `frontend/package.json`（`npm --prefix frontend test` → `node --test ../tests/frontend/*.test.mjs`）、
  Electron/前端用例内部的 `require` 与源码相对路径；`electron-builder.yml` 去掉已失效的
  `!electron/**/*.test.js` 排除项。文档（`AGENTS.md`、`docs/测试手册.md`、`docs/开发指南.md` 等）
  路径引用一并更新，`docs/测试手册.md` 新增 §1.4「测试目录结构」。
- **运维脚本分组**：8 个只读诊断/探针脚本（`diag_*.py`、`probe_*.py`）从 `scripts/` 根移到
  `scripts/diagnostics/`，`scripts/` 根只保留构建、发版、迁移与门禁入口脚本；文档与
  `test_diag_rate_limit.py` 的脚本路径同步更新；顺手清理仓库根 8 个 gitignore 的 `zsxq-tests-*` 测试临时目录。

---

## [1.1.0] - 2026-12-15

### 新增
- **群活跃度看板**：数据中心顶部新增「群活跃度」卡片，按群看最近 7 / 30 / 90 天或 1 年。四格指标（话题数含评论数、活跃日日均、每帖互动、精选占比 + 连续发布天数）、月度趋势柱、按星期分布、按小时热力、核心作者前 5（带占比条）。**全部指标由本地库统计，不产生任何平台请求**——这是它敢随便切群切窗口的前提（`GET /api/groups/{groupId}/activity?days=`，读 `topics`/`comments`/`users`，只读连接）。`create_time` 是定宽 ISO 串，用 `>= start_text` 走索引比较，不在 SQL 里套日期函数（那会让索引失效）。月度序列从窗口起点补到当月、最多 12 个月、空月给 0，前端不用补洞。图表用纯 CSS 柱子与色块绘制，**不引入图表库**（依赖里没有 recharts/d3，离线打包也不允许随手中新依赖）。回归 `tests/test_group_activity.py`（4 项：时间窗过滤、月份连续、时段分布、连续天数与作者）
- **话题表格导出（CSV）**：群详情 →「导出」新增第三种格式「表格 (.csv)」，一行一个话题，列含话题 ID、类型、标题、作者 ID、创建时间、精华/置顶、点赞/评论/阅读/浏览人数/赞赏、标签与正文摘要（前 200 字）。范围与筛选完全复用 PDF/Word 的 `_resolve_pdf_topic_ids()`（选中 / 最新前 N / 全部 + 搜索词 + 标签），所以三种格式导出的行集合一致。**没有引入 `openpyxl`**：`pyproject.toml` 无该依赖，新增会连带改离线 wheelhouse 与 PyInstaller hooks；改用 CSV + `utf-8-sig` BOM（Excel 双击中文不乱码）、`\r\n` 行尾、标题与摘要压成单行避免行高被撑开。端点 `POST /api/topics/export-csv`（挂 `require_export_license`），前端 CSV 走同步下载不走后台任务。**实测**（真实库）：51111528121184 群 51 行 / 25.5 KB、15284248885222 群 7692 行 / 3.5 MB，均在 1 秒内完成。回归 `tests/test_topic_csv_export.py`（5 项，校验表头与数据行同宽、BOM、摘要单行、范围口径、无匹配 404）
- **本地全文检索（FTS5 + 中文双字切分）**：话题搜索原为 `title LIKE '%kw%' OR talks.text LIKE ... OR questions.text ... OR answers.text ...`，1.39 GB 的库上每次都要扫三张子表（34–39 ms），且搜索框只对标题/问答生效、正文命中率低。现在新增 `topic_search_fts`（FTS5 虚拟表，rowid = `topic_id`），索引侧与查询侧共用同一正则 `[\u4e00-\u9fff]+|[A-Za-z0-9_]{2,}`：汉字取相邻双字 bigram、英文取整词小写，查询多片段用 `"a" AND "b"` 组合。否决 `unicode61`（整段汉字一个 token，2 字搜不到 4 字）与 `trigram`（要求 ≥3 字符，而 2 字中文词最常见）。单字汉字不生成 token，自动退回 LIKE，功能不降级。**实测**（7692 条 / 1390.1 MB 副本）：重建 2.4 秒，库增 31.8 MB（约 2%）；查询 `星球` 2.0ms vs 38.5ms、`AI` 2.0ms vs 34.5ms、`复盘` 0.0ms vs 39.0ms，**快 20–40 倍**；`副业` 命中 13 vs 11，因为索引含 answers/articles 而原 LIKE 漏了一路
- **索引维护的两个入口**：采集/导入时在 `_import_topic_data_once` 的 `RELEASE SAVEPOINT` 之前与话题同一事务写入（`index_topic` 失败被捕获，不阻断导入）；老库补索引走「数据中心 → 搜索索引」的 `POST /api/groups/{group_id}/search-index/rebuild`（后台任务，分批 200，与采集/下载同群互斥）或 CLI `python scripts/rebuild_fts.py --all`。新增 `GET /api/groups/{group_id}/search-index/status` 与前端 `SearchIndexCard`（每群「已索引/总话题」+ 重建按钮 + 轮询），`GET /api/topics` 在 FTS 可用时改走 `t.topic_id IN (SELECT rowid FROM topic_search_fts WHERE topic_search_fts MATCH ?)`，count 复用同一条件
- **建索引失败的原因要看得见**：`attempt to write a readonly database` 曾被归因为「应用占用 WAL」，实为**当前进程对该数据目录没有写权限**——WAL 库打开时要建 `-shm`，建不出来 SQLite 就把连接降级成只读，于是 `CREATE VIRTUAL TABLE` 报 readonly、`BEGIN IMMEDIATE` 却成功（这个组合最容易被当成锁冲突）。取证方式与绕行做法（复制到可写目录重建 → `wal_checkpoint(TRUNCATE)` → 回填）写进 `AGENTS.md` §1.11 与维护手册 §4.2。`topic_search.ensure_schema()` 失败时把原文记到 `LAST_SCHEMA_ERROR`（原来只有返回值 bool，分不清「没编译 FTS5」与「库只读」），`scripts/rebuild_fts.py` 失败时打印原因与处置建议，`--list` 打不开库不再抛 traceback。**注意索引条数可能比话题数少 1–2 条**：正文只有 emoji 或单字的话题切不出中文双字，属正常。回归 `tests/test_topic_search_fts.py`（7 项，含只读库必须留下 readonly 原文）

### 变更
- 整改复现核查后补两处噪声与一处体验缺口（2026-12-15 晚，全部来自当天安装版真实日志）：① `task_runtime._infer_task_log_level` 把「⚠️ 命中全局重试错误码 1059，等待2秒后重试 (第1/10次)」判成 ERROR——它含「错误」二字但只是节流过程，现在命中 `_RETRY_PROGRESS_PATTERN`（命中全局重试/等待 N 秒后重试/重试成功/第 x/y 次）且不带 ❌/traceback 时降为 WARNING，另把「重试成功」明确归到 INFO（原来因含「重试」被判 WARNING）；② `favorites_routes.sync_platform_favorites` 遇 1059 直接抛 502，前端当「后端挂了」，用户连点两次就连吃两个 502，现改为 **429 + 剩余冷却秒数 + 「本次未改动本地缓存」**，首屏就撞冷却时同样直接 429（原来会返回「同步成功 0 条」，看起来像平台收藏被清空）；③ `docs/开发指南.md` 的 `main.py` 行数 797 → 755 对齐。新增回归 `tests/test_favorites_sync_rate_limit.py`（2 项，已登记 `run_module_tests.py` 与 `测试手册.md`）与 `test_task_log_window.py::test_retry_progress_line_is_warning`
- 拆分收口（第十九刀之后）：`backend/main.py` 停在 **755 行**（`12322 → 755`，-93.9%，共 19 刀），此后不再拆。剩下的不是漏搬，而是本就属于装配层：`lifespan`、两条 HTTP 中间件、`/`+`/api/health`+`/api/shutdown` 三条入口、四个被 3 个以上域注入的共享能力（`remove_sqlite_file`/`close_runtime_handles`/`_ensure_no_active_tasks`/`_invalidate_group_storage_cache`）、`_build_export_manifest` 与 `_download_topic_archive_response`，以及 15 个 `configure()`。再往外搬只会让 main 变成「纯转交」，函数体换个位置、依赖方向不变；判据写进 `AGENTS.md` §2.9——只有「某能力被第 2 个域复用」或「某段逻辑出现跨域 bug」时才再开刀，且新模块必须能说清谁依赖它、为什么不能留在调用方。同时把 ffmpeg 残留的评估结论（包内本无 ffmpeg、清理省 0 体积、死代码约 150 行、要做就成主题一起做并真出一条包）一并固化，避免后来人重复盘查
- 第十九刀：把采集「话题时间进度」四件套从 `main.py` 抽到 `backend/topic_time_progress.py`（约 80 行 / **零注入**）：`_get_latest_topic_time`、`capture_topic_time_baseline`、`check_topic_time_progress`、`topic_time_reached_window`（原 `_topic_time_reached_window`，搬过去去掉私有下划线；main 用 `as` 别名保留装配处旧名，`configure()` 一行未改）。依赖全是独立模块（`crawl_helpers._open_local_topics_db`、`runtime_state.current_tasks`、`task_runtime.add_task_log`），所以不需要注入、也没有反向 import。main 797 → **755** 行（累计 12322 → 755，-93.9%）。三个消费者（`crawl_routes` 的基线、`schedule_routes` 的三项、`task_runtime` 的收尾检查）都从 main 的 `configure()` 拿，运行时冒烟确认它们 `is` 同一函数；时段判定实测 `2026-12-15T15:30 / 15:00-16:00 → True`、`09:00 → False`。接口面 120 条不变、pytest 417 passed、ruff 全清、static_check 9 通过 / 0 失败、mypy 140（基线 140）；三个函数逐字节一致（第四个仅函数名去掉下划线）
- 第十八刀：解掉「路由域反依赖路由域」这条结构债。把 `_topic_image_jobs`/`_topic_image_locks`/`_topic_image_generations`/`_topic_image_jobs_lock` 与只读访问器 `active_topic_image_jobs()` 从 `image_routes.py` 下沉到新模块 `backend/topic_image_state.py`（约 45 行）。`image_routes` 改为 `from .topic_image_state import ...` 拿**同一批对象**（写入权仍在它：`set_topic_image_save`、关闭删除、代数递增），`topic_routes` 的群话题列表直接读新模块，不必再 import 整个图片域。实测依赖面比原判断小：真正用它的只有 `topic_routes` 一处（`crawl_routes`/`group_routes`/`file_routes` 对 `image_routes` 的依赖是 `trigger_crawl_image_backfill`、`_clear_group_image_cache`、`_topic_image_bytes_resolver` 这类**真实能力**，不算债），所以这条债的收益是把「读一个 dict」和「拉进 secure proxy + BLOB 回填」解耦，不再宣称四条域都能解耦。运行时冒烟：4 个容器与访问器在 `image_routes`/`topic_image_state`/`topic_routes` 之间全部 `is` 同一对象。接口面 120 条不变、pytest 417 passed、ruff 全清、static_check 9 通过 / 0 失败、mypy 140（基线 140）
- `backend/main.py` 第十六/十七刀：新增 `backend/config_routes.py`（108 行 / 2 条路由 / 零注入）与 `backend/group_admin_routes.py`（175 行 / 2 条路由 / 注入 4 项），main 977 → **797** 行（累计 12322 → 797，-93.5%），这是**第一次 main 自己不再持有任何业务路由**：`/api/config` GET/POST 与 `GET /api/groups/{id}/export`、`DELETE /api/groups/{id}` 全部出栈，main 只剩 `/`、`/api/health`、`/api/shutdown` 三条入口与装配代码。配置域零注入（`config_writer`/`secret_store`/`crawler_registry`/`load_config` 全是独立模块）；群维护域注入 4 项——`build_manifest`（**必须与 `export_routes` 共用 main 的 `_build_export_manifest`**，它拼账号侧成员数/试用期，各写一份会让单群导出与全量导出的清单口径分叉）、`remove_sqlite_file`（与清空话题库/文件库共用）、`_group_storage_cache` 与锁（按对象身份，只删本群体积条目）。正文沿用 main 私有名，模块内用同名占位符承接、`configure()` 用 `globals().update()` 替换，6 个对象逐字节一致。**这一刀再暴露两个「ruff 吃导入」的新变体**：① `clear_account_detect_cache` 只有 `update_config` 在用，搬走后从 main 消失，4 个测试文件读 `backend_main.clear_account_detect_cache` 直接 AttributeError；② `get_db_path_manager` 同理由 main 消失，5 个测试文件（`test_readonly_page_connections`、`test_task_params_and_download_fixes`、`test_image_backfill_progress`、`test_image_backfill_cookie_precheck`）报 AttributeError/NameError。处理仍是把读取点/ patch 目标改指实现模块（`crawler_registry`、`db_path_manager`、`task_runtime`、`license_routes`、`runtime_state`）；`test_license_signature` 的导出闸门断言改为从 `license_routes` 取依赖对象再比对 `route.dependant.dependencies`，断言口径不变。接口面 120 条不变、pytest 417 passed、ruff 全清、static_check 9 通过 / 0 失败、mypy 140（基线 140）；运行时冒烟：缓存 dict 与锁 `is` 同一对象、4 项注入全部装配、`GET /api/config` 200、导出不存在群 404
- `backend/main.py` 第十五刀：群目录域搬到 `backend/group_catalog.py`（575 行），main 1544 → 977 行（累计 12322 → 977，-92.1%）。搬走 15 个对象 / 约 460 行正文、**0 条路由**（这是能力层，不是路由层）：本地群扫描 `scan_local_groups`（含 `LOCAL_OUTPUT_DIR`/`LOCAL_SCAN_LIMIT`/`_safe_listdir`/`_collect_numeric_dirs`）、平台群列表 `fetch_groups_from_api` 与它的 TTL 缓存/失败负缓存/按 Cookie 分锁（`_groups_fetch_cache`/`_groups_fetch_locks`/`_groups_fetch_meta_lock`/`_lock_for_cookie`）、`fetch_home_groups`、`clear_home_groups_cache`、`_persist_group_meta_local`、`_load_account_groups_meta_map`、`get_local_group_meta`。**零注入**（全走独立模块：`crawl_helpers` 的闸门与缓存、`rate_limit_guard` 冷却、`crawler_registry` 的 Cookie、`archive_utils` 的账号元信息映射），因此模块内没有 `configure()`。两个「看起来该跟着搬」的东西故意留在 main：`_group_storage_cache` 与锁（按对象身份注入给 `crawl_routes`/`task_runtime`/`stats_routes`）、`_invalidate_group_storage_cache`（原地清空同一 dict）。模块自带 `data_dir` 解析块（`packaged_path.get_data_dir()`，ImportError 回退仓库根）——`LOCAL_OUTPUT_DIR` 在 import 期就要拼绝对路径，缺它会 F821。**这一刀暴露了第三类「ruff 吃导入」**：除函数 re-export 外，**模块级第三方导入**也会被删——main 不再使用 `requests`，ruff 直接删掉 `import requests`，于是 `@patch("backend.main.requests.get")`（`test_image_refresh_errors.py` 10 处、`test_image_refresh_transient.py` 6 处）与 `monkeypatch.setattr(backend_main.requests, ...)`（`test_security_hardening.py`）共 17 条用例 AttributeError；处理仍是把 patch 目标改指实现模块（图片刷新 → `image_routes.requests`、文章抓取 → `crawl_helpers.requests`）。用例 patch 目标另改指 `group_catalog`：`test_groups_fetch_cache`（7 处）、`test_account_group_detect`（`fetch_groups_from_api` 调用点 + patch）、`test_local_first_groups`（2 处）。接口面 120 条不变、pytest 417 passed、ruff 全清、static_check 9 通过 / 0 失败、mypy 140（基线 140）；搬移前后 10 个函数逐字节一致，`_local_groups_cache` 与 4 个函数在 main/新模块间 `is` 同一对象
- 拆分审计与收尾清理（第五～十四刀之后）：① 删掉 main.py 里 4 个零引用常量（`GROUPS_FETCH_CACHE_TTL_SECONDS`、`GROUPS_FETCH_FAILURE_TTL_SECONDS` 及 `HOME_GROUPS_*` 两个兼容别名——TTL 早已由 `_runtime_settings()` 逐次读取，留着的常量改了不起作用）与 2 个搬走后无人使用的 Pydantic 模型（`GroupInfo`、`TaskResponse`）；② 补齐拆分漏改的文档——`docs/开发指南.md`（模块表改为「装配层 + 16 个 `*_routes.py`」、路由出处、加端点示例改成往域模块加 `@router`、导出实现位置改指 `archive_utils`/`import_routes`/`topic_routes`）、`docs/软件大纲.md`（main.py 职责与「1.1 万行单体」表述、任务段归属改指 `task_runtime`/`task_api_routes`）、`docs/维护手册.md`（`TASK_LOG_MEMORY_LIMIT`/`MAX_RETAINED_FINISHED_TASKS` 实际在 `runtime_state.py`）、`docs/测试手册.md`（用例归属 main.py → task_runtime/image_routes/task_api_routes）；③ `AGENTS.md` 第 2 节第 9 条补「每刀收尾自检清单」（路由集合、正文逐函数、状态身份、configure 覆盖、文档同步五处易漏项）与两条已知结构债。审计结论：四道门禁全绿，路由集合拆前拆后完全一致（120 路径 / 131 方法-路径对），13 个函数逐字节一致，无循环导入，14 个 `configure()` 全部装配
- `backend/main.py` 第十四刀：任务与日志域搬到 `backend/task_api_routes.py`（285 行），main 1821 → 1544 行（累计 12322 → 1544，-87.5%）。搬走 11 个对象 / 228 行正文、11 条路由：`GET /api/overview/revision`、`GET /api/tasks`、`GET /api/tasks/{task_id}`、`POST /api/tasks/{task_id}/stop|pause|resume`、`GET|DELETE /api/task-logs/history`、`GET /api/tasks/{task_id}/logs`、`GET /api/tasks/{task_id}/stream`（SSE），含 `mark_image_backfill_stopped`（被「停止任务」调用，跟着停止入口一起走）。**零注入**：任务表/日志窗口/SSE 连接表/组任务租约全在 `runtime_state`，生命周期函数在 `task_runtime`，日志文件读取在 `logger_config`，图片进度在 `image_backfill_progress`，因此模块内没有 `configure()`。两条图片薄路由没有搬进任务域，而是归位到 `image_routes`：`GET /api/groups/{group_id}/topics/{topic_id}/images/status`、旧版 `GET /api/proxy/image`（它们只是图片域的转发壳，放进任务域会让图片能力与它的 HTTP 面分家）。搬移前用 AST「域内外引用收敛」确认 13 个对象零域外引用，搬完用「逐函数对比搬移前后正文」脚本验证 13 个函数逐字节一致。**这一刀再次踩到 `ruff --fix` 吃掉 re-export 的坑**：main 里 `task_logs`/`task_log_offsets`/`task_log_sequences`/`task_log_metadata`/`sse_connections`/`_log_absolute_range`/`pause_task`/`resume_task`/`read_task_log_file`/`get_data_revision` 被判未使用导入而删除，`test_task_log_window.py`、`test_security_hardening.py`、`test_task_params_and_download_fixes.py` 共 10 条用例 AttributeError；处理方式是把用例里的 `backend_main.X` 改指**实现模块**（`runtime_state`/`task_runtime`/`task_api_routes`），而不是在 main 里补回 re-export（补了下一轮还会被删）。另改指：`test_image_backfill_progress`（`mark_image_backfill_stopped` → `task_api_routes`）、`test_overview_revision`（端点实现）、`test_image_save_policy`（`get_topic_image_status` 实现在 `image_routes`）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）。此刻 main 只剩装配：`lifespan`、`include_router` 与各域 `configure()`、两条 HTTP 中间件、根/健康/关闭、`/api/config` GET/POST、`/api/groups/{id}/export`、`DELETE /api/groups/{id}`
- `backend/main.py` 第十三刀：群详情域搬到 `backend/group_routes.py`（516 行），main 2266 → 1821 行（累计 12322 → 1821，-85.2%）。搬走 9 个对象 / 423 行正文、7 条路由：`GET /api/groups/{group_id}/info`、`meta`、`digests`、`digests/fetch`、`stats`、`gap-candidates`、`database-info`，含 `DigestFetchRequest`、`fetch_group_digests`(172 行)、`get_group_stats`、`GROUP_INFO_CACHE_TTL_SECONDS`。只注入 1 项 `get_local_group_meta`（本地群元信息被导入域、采集/群列表域共用，各持一份会出现两套口径），同样晚绑定 lambda。平台出网仍走 `crawl_helpers` 页面缓存（群信息 5 分钟 TTL），读路径不写库。**顺带修掉一个真实回归**：`ruff --fix` 认定 main 里 `get_cookie_for_group` 已成为未使用导入而删除，`image_cache_manager._group_cookie_provider()` 的**函数内延迟导入** `from .main import get_cookie_for_group` 随即在运行期与 mypy 双重报错（`Module "backend.main" has no attribute ...`，mypy 141 顶高基线 1 条），已改为直接 `from .crawler_registry import get_cookie_for_group`。用例 patch 目标改指：`test_local_first_groups`（`group_routes.get_local_group_meta` 与 `get_group_meta_local_http` 调用点）、`test_rate_limit_and_partial_failure`（页面缓存实现改打 `crawl_helpers`）、`test_image_backfill_cookie_precheck`（Cookie 解析实现在 `image_routes`）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）
- `backend/main.py` 第十二刀：采集/群列表域搬到 `backend/crawl_routes.py`（970 行），main 3110 → 2266 行（累计 12322 → 2266，-81.6%）。搬走 19 个对象 / 820 行正文、7 条路由：`POST /api/crawl/{historical,all,incremental,latest-until-complete,range}/{group_id}`、`GET /api/groups`、`POST /api/local-groups/refresh`，含 `run_crawl_historical_task`(74 行)、`run_crawl_time_range_task`(201 行)、`get_groups`(140 行)、`_group_storage_sizes_for`、`_get_group_storage_size`、`_report_account_groups_failure` 与两个 TTL 常量（`LOCAL_GROUPS_CACHE_TTL_SECONDS`/`GROUP_STORAGE_CACHE_TTL_SECONDS`，`os.environ` 覆盖语义不变）。注入 7 项：`_group_storage_cache`/`_group_storage_cache_lock`（**按对象身份**，main 的 `_invalidate_group_storage_cache()` 还在原地清它）、`_persist_group_meta_local`、`capture_topic_time_baseline`、`fetch_home_groups`、`get_local_group_meta`、`scan_local_groups`（函数类走晚绑定 lambda）。搬移过程修掉两个自己造成的坑：① 批量删除 `from datetime import datetime` 时把两处**函数内局部 import** 一并删掉，导致 `filtered = []` 那一行的缩进被吃掉（已恢复局部 import，并用「逐函数对比搬移前后正文」脚本验证 17 个对象全部逐字节一致）；② 注入名写成 `globals()` 循环赋值，静态检查看不到定义（已改为显式 `x: Any = _not_configured(...)`）。用例 patch 目标改指：`test_groups_fetch_cache`、`test_local_first_groups`、`test_group_list_cache`（含把同一份缓存 dict 同时挂到 main 与 crawl_routes，保持身份）、`test_account_group_detect`（探测实现在 `crawler_registry`，`fetch_groups_from_api` 仍打 main）、`test_task_params_and_download_fixes`（`CrawlTimeRangeRequest`）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）
- `backend/main.py` 第十一刀：账号域搬到 `backend/account_routes.py`（224 行），main 3290 → 3110 行（累计 12322 → 3110，-74.8%）。搬走 12 个对象 / 162 行正文、9 条路由：`/api/accounts` 增删查、`POST /api/groups/{group_id}/assign-account`、`GET /api/groups/{group_id}/account`、`GET/POST /api/accounts/{account_id}/self`、`GET/POST /api/groups/{group_id}/self`，以及 `AccountCreateRequest`/`AssignGroupAccountRequest`/`_fetch_and_store_account_self`。这一刀**零注入**：账号库 `accounts_sql_manager`、账号信息库 `account_info_db`、Cookie 解析与账号探测 `crawler_registry`、错误码归一 `zsxq_retry`、1059 冷却 `rate_limit_guard` 全是独立模块，直接 import 即可，因此模块内没有 `configure()`，也不存在「忘装配」风险。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）
- `backend/main.py` 第十刀：文件域搬到 `backend/file_routes.py`（771 行），main 3975 → 3290 行（累计 12322 → 3290，-73.3%）。搬走 11 个对象 / 674 行正文：`FileDownloadRequest`、`run_file_download_task`(139 行)、`run_single_file_download_task_with_info`(164 行)、`collect_files`、`download_files`、`download_single_file`、`get_file_status`、`check_local_file_status`、`get_file_stats`、`clear_file_database`、`get_files`，共 8 条路由。只注入 1 项 `remove_sqlite_file`（与「删除群」「清空话题库」共用同一份 sqlite 清理逻辑），同样晚绑定 lambda。下载并发闸 `file_downloader_instances` 与任务五件套仍取自 `runtime_state`/`task_runtime`，模块内不复制任何状态。用例 patch 目标改指 `file_routes`：`test_file_download_filters`（`create_task`/`_spawn_task_worker`/`get_cookie_for_group`/`update_task`/`add_task_log`/`is_task_stopped`/`run_file_download_task`/`FileDownloadRequest`）、`test_task_params_and_download_fixes`（`FileDownloadRequest`、`_open_local_files_db`、`get_file_stats`）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）
- `backend/main.py` 第九刀：话题域搬到 `backend/topic_routes.py`（1073 行），main 5115 → 3975 行（累计 12322 → 3975，-67.7%）。搬走 20 个对象 / 925 行正文：`GET /api/topics`、话题详情 `GET /api/topics/{topic_id}/{group_id}`、`export-md`、`export-pdf` + `export-pdf-task` + `GET /api/pdf-exports/{task_id}/download`、`refresh`、`fetch-comments`、`DELETE` 单帖、`fetch-single`、标签两条、`GET/DELETE /api/groups/{group_id}/topics`、`POST /api/topics/clear/{group_id}`，以及 `TopicsPdfExportRequest`、`_build_export_document`、`_fetch_article_markdown`、`_resolve_pdf_topic_ids`、`run_pdf_export_task`。搬移前用 AST「域内外引用收敛」确认这 20 个对象只被域内引用，域外只剩两项共用能力需注入：`download_topic_archive_response`（与群导出/专栏导出共用 ZIP 响应构造）、`remove_sqlite_file`（与删除群共用 sqlite 清理）——都用**晚绑定 lambda**，保证测试 patch `main.*` 仍生效。搬过来的正文沿用 main 的私有名 `_download_topic_archive_response`，`configure()` 里同步一份别名，没有为了改下划线去动 900 行正文。用例 patch 目标改指 `topic_routes`（`test_docx_export` 的 `TopicsPdfExportRequest`/`_build_export_document`、`test_security_hardening` 的 `_fetch_article_markdown`）；`test_group_list_cache` 的 handler 归属链改为 `topic_routes → image_routes → main`。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140（基线 140）
- `backend/main.py` 第八刀 3/3：图片入库域搬到 `backend/image_routes.py`（1804 行），main 6727 → 5115 行（第八刀三轮合计 -2835）。搬走 43 个函数与 6 组常量/状态：BLOB 回填主循环 `run_image_backfill_task`、`trigger_crawl_image_backfill`、启动续跑 `resume_incomplete_image_backfills`、话题图片状态/保存/删除（`_get_topic_image_status`、保存/删除一族）、`/api/proxy-image` 安全代理与下载器/解析器一族、`/api/images/*` 路由；`_topic_image_jobs` / `_topic_image_locks` / `_topic_image_generations` / `_auto_backfill_active` 及其锁随域一起搬走（main 不留副本，否则并发保护分裂）。main 的 `get_group_topics` 原先直读 `_topic_image_jobs`，改为调新增访问器 `image_routes.active_topic_image_jobs(group_id)`。只注入 2 项 main 侧能力：`fetch_home_groups`（复用 TTL 缓存 + 账号级 1059 冷却）、`get_local_group_meta`（入库写进度要群名称），且都用**晚绑定 lambda**——早绑定会让 `test_image_backfill_cookie_precheck` 里 patch `main.fetch_home_groups` 失效。9 个用例文件的 patch 目标改指 `image_routes`（`test_image_save_policy`、`test_image_refresh_errors/transient`、`test_image_backfill_progress`、`test_image_proxy_pool`、`test_docx_export`、`test_group_list_cache` 等）。顺带把 `favorites_routes` 的 `trigger_crawl_image_backfill` 参数类型从 `Callable[..., None]` 放宽为 `Callable[..., Any]`（该函数实际返回 task_id），`active_topic_image_jobs` 的 `group_id` 放宽为 `Any`（调用方传 int）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 140，`MYPY_BASELINE_ERRORS` 随棘轮下调到 140
- `backend/main.py` 第八刀 1/3：通用出网/缓存/打开数据库工具抽到 `backend/crawl_helpers.py`（235 行），main 7950 → 7855 行。搬走 `async_requests_get`、`build_stealth_headers`、页面出网缓存（`_page_cache_get/_put`/`clear_page_outbound_cache` 与 `_page_outbound_cache` 本体）、`_runtime_settings`、`_note_rate_limit`、`_apply_probe_gate`、`_open_local_topics_db`、`_open_local_files_db`、`_validate_public_https_url`、`_async_get_public_https`、`_download_markdown_response`。这些函数只依赖独立模块，**没有 configure 注入**；main 保留同名别名，100+ 处调用点未改，缓存与 main 是同一个对象（冒烟断言 `main._page_cache_put is crawl_helpers._page_cache_put`）。安全用例的 patch 目标随之改指 `crawl_helpers`（`socket.getaddrinfo`、`async_requests_get`、`_async_get_public_https`）
- `backend/main.py` 第八刀 2/3：专栏域搬到 `backend/columns_routes.py`（1156 行），main 7855 → 6727 行（累计 -1223）。搬走 10 条路由（专栏列表/详情/评论、摘要、采集、导出、统计、删除）+ `_fetch_columns_task`(462 行)、`_download_column_file`(132 行)、`get_column_topic_full_comments`(93 行)、`get_group_columns_summary`(98 行) 等 15 个函数、2 个请求模型与 `GROUP_COLUMNS_SUMMARY_CACHE_TTL_SECONDS`。只注入 2 项：`download_topic_archive_response`（与话题导出共用的 ZIP 响应构造）、`trigger_crawl_image_backfill`（图片域仍在 main）；`_topic_time_reached_window` 一类时间窗判定不再需要，其余全部直接 import。用例改打 `columns_routes`（`_write_column_file_part`、`is_task_stopped`）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 141（基线 141）
- `backend/main.py` 第七刀 3/3：定时调度域搬到 `backend/schedule_routes.py`（363 行），main 8216 → 7950 行。搬走 4 条路由（`GET/POST /api/settings/schedule`、`POST /api/schedule/run-now`、`POST /api/schedule/skip-current`）+ 定时轮次实现 `_scheduled_target_groups`/`run_scheduled_cycle_task`/`trigger_scheduled_cycle`，以及两个只服务定时的请求模型 `ScheduleWindowModel`/`ScheduleSettingsRequest`。依赖关系：任务框架、`load_schedule_settings`/`save_schedule_settings`、`ZSXQInteractiveCrawler`、`get_cookie_for_group`、`file_downloader_instances` 等全部改为直接 import 独立模块；只剩 6 项 main 侧能力注入。`ScheduleManager` 单例仍由 main 的 lifespan 创建/停止，注入的是 `get_schedule_manager=lambda: _schedule_manager`——晚绑定，重建单例后不会拿到旧引用；`_topic_time_reached_window` 在模块内改名为 `topic_time_reached_window`。测试 `test_schedule_run_now_passes_all_groups_to_worker` 的 patch 目标与调用点改指 `schedule_routes`。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 141（基线 141）
- `backend/main.py` 第七刀 2/3：统计域搬到 `backend/stats_routes.py`（322 行 / 2 个路由：`GET /api/database/stats`、`DELETE /api/local-data/reset`），main 8452 → 8216 行。搬前先把进程级共享状态收敛：「本地群 ID 缓存」`_local_groups_cache` 从 main 移进 `runtime_state`（群列表、概览、统计域读同一份，各持一份会出现「清了一边、另一边仍命中旧缓存」），`_group_storage_cache` 与其锁留在 main（只服务群体积统计，统计域不直接读）。任务/日志/组任务租约等状态全部继续取自 `runtime_state`，只注入 3 项 main 侧能力：`_ensure_no_active_tasks`、`_invalidate_group_storage_cache`、`close_runtime_handles`。`LOCAL_OUTPUT_DIR` 与 `project_root` 在模块内按与 main 完全相同的表达式解析，不再注入。mypy 从 146 降到 **141**，`MYPY_BASELINE_ERRORS` 随棘轮下调到 141（两段代码搬走后其未标注局部变量在新模块里被补齐）。接口面 120 条不变、pytest 417 passed、ruff 全清
- `backend/main.py` 第七刀 1/3：任务框架搬到 `backend/task_runtime.py`（865 行 / 23 个函数 + 7 个常量），main 9163 → 8452 行。搬走 `create_task`/`update_task`/`stop_task`/`pause_task`/`resume_task`/`complete_crawl_task`/`add_task_log`/`set_task_progress`/`_update_task_progress_from_log`/`_restore_task_logs_from_disk`/`_infer_task_log_level`/`broadcast_log`/日志窗口裁剪与回收/`_spawn_background_task`/`_spawn_task_worker`（出网并发闸）/`_ensure_no_active_group_task`（组任务互斥）等。状态容器**没有新建**：任务表、日志窗口、组任务租约、后台线程/协程登记、出网事件全部来自 `runtime_state`，两边引用同一批对象（冒烟断言 `main.current_tasks is task_runtime.current_tasks`）。只注入两项 main 侧能力：`check_topic_time_progress`、`invalidate_group_storage_cache`。发现并修掉一个隐藏缺陷：任务序号 `task_counter` 原本在 main 里被 `create_task` 与「重置全部数据」共同读写，搬走后会分裂成两份 int（重置后新任务 ID 可能与旧任务重号），改为 `runtime_state.next_task_sequence()`/`reset_task_sequence()` 单一真值。测试侧按约定把 patch 目标改指实现模块：`tests/test_security_hardening.py`（`log_task_event` 7 处、`_release_group_task` 3 处）、`tests/test_task_log_window.py`（窗口上限与 `MAX_RETAINED_FINISHED_TASKS`、`_infer_task_log_level` 12 处）、`tests/test_rate_limit_and_partial_failure.py`（`update_task`/`check_topic_time_progress`）——打 main 只改别名，内部调用不受影响。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 146（基线 146）
- `backend/main.py` 第六刀 2/4：导入域搬到 `backend/import_routes.py`（760 行 / 7 个路由），main 9814 → 9163 行。搬走的是整条导入链路：`IMPORT_STRATEGIES`、`MAX_IMPORT_*` 五个上限、`_find_group_db_entry`、`_load_group_statistics_from_zip`、`_sync_group_count_fields`、`_enrich_import_manifest_with_archive_counts`、`_parse_import_archive`、`_get_import_conflicts`、`_get_local_group_statistics`、`_table_exists`、`_validate_import_archive`、`_read_import_archive(_path)`、`_build_import_preview`、`_extract_archive_to_temp`、`_find_extracted_group_dir`、`_conflict_paths_for`、`_backup_group_dir`、`_restore_group_dir`、`_write_import_report`、`_persist_imported_group_meta`、`_extract_import_archive` 与 `/api/import/*` 7 条路由。这些 helper 经 AST 反查确认只在本域内被引用（每项 2–3 处命中全落在导入区），因此可以整体搬。`data_dir` 改为模块内按 `get_data_dir()` 自行解析（与 main 同一口径），`import_progress`/`import_progress_lock`/`bump_data_revision`/`set_import_progress` 直接从 `runtime_state` 取，`archive_utils` 的 zip/统计 helper 按原别名导入；只剩 3 项 main 侧能力用 `configure()` 注入——`scan_local_groups`、`get_active_task_ids`、`_persist_group_meta_local`（后者定义在 main 更靠后位置，故 configure 放文件末尾）。测试侧 `tests/test_security_hardening.py` 的 3 处 patch 目标改指 `import_routes`（按 AGENTS 约定，打 main 会打空）。接口面 120 条不变、pytest 417 passed、ruff 全清、mypy 146（基线 146）
- `backend/main.py` 第六刀 1/4：收藏域搬到 `backend/favorites_routes.py`（7 个路由：`/api/groups/{group_id}/favorites/{count,topics,sync-platform,missing,fetch-missing}` 与 POST/DELETE `{topic_id}`），main 10219 → 9814 行。`TOPIC_GONE_ERROR_CODES` 移到 `zsxq_retry.py`（与 `ANTI_CRAWL_ERROR_CODE`、`GLOBAL_API_RETRY_CODES` 同属错误码分类），main 保留别名导入。main 侧 11 项能力用 `configure()` 注入：本地话题库、隐蔽头、风控登记、可中断等待、任务五件套、`_spawn_task_worker`、`trigger_crawl_image_backfill`
- `backend/main.py` 第五刀：删除 351 行零调用死代码（10573 → 10219 行），拆分为 3 段不动任何行为。`_download_column_video()`（195 行，m3u8 + `subprocess` + ffmpeg）与 `run_single_file_download_task()`（158 行）经全仓库反查（`backend/`、`tests/`、`scripts/`、`electron/`、`frontend/src/`，含字符串匹配）确认**定义之外零引用**：前者自 v1.0.0 起就与「视频不下载不入库」的约定互斥，实际在用的是 `run_single_file_download_task_with_info`。删除后二次扫描零引用函数为 0 个，说明没有级联孤儿；`AGENTS.md` 1.8 同步改写。mypy 从 148 降到 146，`MYPY_BASELINE_ERRORS` 随棘轮下调到 146（Python 3.12 + requests 2.34.2 与本地 3.13 双环境实测均为 146）
- `backend/main.py` 第四刀拆分（11087 → 10572 行）：新增 `crawler_registry.py`（约 640 行），承载此前一直卡在 main 的爬虫单例与账号/Cookie 域——`crawler_instance` + `get_crawler`/`get_crawler_for_group`/`get_crawler_safe`/`get_crawler_instance`/`set_crawler_instance`/`reset_crawler`、Cookie 解析（`cookie_looks_valid`、`get_primary_cookie`、`is_configured`）、账号探测（`ACCOUNT_DETECT_MAX_WORKERS`、`_account_detect_cache`、`build_account_group_detection`、`get_cookie_for_group`、`_fallback_cookie_from_accounts`、`_healthy_cookie_from_accounts`、`get_account_summary_for_group_auto`）、`config.toml` Cookie 自愈（`_config_cookie_heal_state`、`heal_config_cookie`）。账号探测要知道每个账号能访问哪些群，必须复用 main 那套带 TTL 缓存、账号级 1059 冷却与出网闸门的群列表请求，因此出网层用 `crawler_registry.configure(fetch_home_groups=..., clear_home_groups_cache=...)` 注入，未注入时调用抛 `RuntimeError`。main 侧保留别名导入（`heal_config_cookie as _heal_config_cookie` 等），23 处调用点一行未改；`crawler_instance` 的三处写入改走 `reset_crawler()`/`get_crawler_instance()`，否则 main 侧赋值只改本地名字、registry 不知情。接口面总数不变（`static_check.py` 仍 120 条），mypy 基线保持 148。
  运行时冒烟：注入两项均为 true、11 个 main 别名无缺失、真实环境 `get_primary_cookie()` 取到 71 字符合法 Cookie、`set_crawler_instance` → 取回同一对象 → `reset_crawler` 后为 None、启动自愈返回 `skipped`（配置 Cookie 本身合法，不写文件）
- `backend/main.py` 第三刀拆分（11951 → 11087 行）：新增 `archive_utils.py`（归档包共用层：output 目录解析、zip 路径安全、群元信息合并、`build_export_manifest`、`zip_directory_with_manifest`；账号侧元信息由调用方以 `account_meta_map` 注入，模块本身不出网）、`export_routes.py`（`/api/export/*` 7 个路由 + 后台导出任务，`spawn_task`/`build_manifest` 由 `configure()` 注入）、`validators.py`（`validate_group_id`/`validate_pagination`）；`require_export_license()` 下沉到 `license_routes.py`，main 与 export_routes 共用同一依赖。同时把 `/api/settings/crawler`、`/api/settings/downloader` 共 4 个路由搬进 `settings_routes.py`，取爬虫实例的能力用 `configure(get_crawler_safe=...)` 注入。接口面总数不变（`static_check.py` 仍 120 条），mypy 基线保持 148。
  真实数据回归：用群 `142525581452` 的真实库跑通 md（666 字符）/pdf（6010 字节、`%PDF` 头）/docx（37488 字节、PK 头）/zip（manifest `schema_version=2`、`topics_count=60`）
- `backend/main.py` 第二刀拆分（12322 → 11951 行，`@app` 路由 125 → 116）：按「自包含域」搬出三个 `APIRouter` 与一个配置工具模块——`settings_routes.py`（`/api/settings/crawl`、`/api/settings/runtime`、`/api/runtime/rate-limit`）、`cache_routes.py`（`/api/cache/images/*`）、`mcp_routes.py`（`/api/mcp/prompt`、`/api/assets/mcp.svg`）、`config_writer.py`（`upsert_toml_value`/`read_config_text`/`get_writable_config_path`，设置域与 main 共用，main 保留旧名别名）。接口面总数不变（`static_check.py` 仍 120 条）。
  当时留在 main 的两类（依赖爬虫单例的 `/api/settings/crawler|downloader`、`/api/export/*`）已在第三刀用 `configure()` 注入解决。拆分约定见 `AGENTS.md` 第 2 节第 9 条

### 维护
- 文档体系整理（2026-12-15）：① **两处合并**——`docs/测试用例维护手册.md` 并入 `docs/测试手册.md` §10「写用例：规则、模板与流程」（296 行，标题降级为 `### 10.x`）；根目录 `DESKTOP_APP.md` 拆解后删除，其数据目录/迁移、开发模式、导入包结构（ZIP 结构与 manifest 字段表）、FAQ 分别并入维护手册 §1/§6/§8、开发指南 §1/§8.4 与打包指导——原文件后半段「安装版与绿色版数据都在 exe 同级」与代码实际行为（安装版用 `%APPDATA%\zsxq-crawler-desktop`，仅 portable 在 exe 同级）矛盾，以 `electron/main.js:getDataDir()` 为准重写。② **新增两份**——`docs/数据字典.md`（三库 + 配置库的真实表结构、图片三态、索引与幂等键、6 条排障 SQL、改表四条硬规则）与 `SECURITY.md`（威胁模型、渲染进程/本机 API/出网/凭据四层防线、6 条已知限制、漏洞上报流程）。③ **新增 `docs/README.md`** 作为文档唯一入口（按角色导航、16 份文档职责边界、改动→同步矩阵、已合并去向、4 条维护规则）。④ 修正三处过时引用：`CONTRIBUTING.md` 与 `README.md` 的仓库地址（`2977094657` → `iamyouyb00`）、`COMMERCIAL_LICENSE.md` 指向已不存在的 `闭源商业分发边界说明.md`、维护手册补注安装目录实为 `C:\Program Files\zsxq-crawler-desktop`（取 `package.json` 的 `name` 而非中文 `productName`）。`doc-links` 检查由 32 条增至 92 条，全部通过
- 仓库文件整理：`scripts/打包指导.md` 移入 `docs/打包指导.md`（文档统一在 `docs/`，同步更新 `AGENTS.md` 1.5 与 `docs/开发指南.md` §8 的链接）；`QQ.jpg` 移入 `images/`，`images/_Image.png`、`images/QQ20250703-170055.png` 重命名为 `logo.png`、`cli.png` 并更新 `README.md` 引用；删除与 `assets/README.md` 内容重复的 `assets/.gitkeep`
- 清理本地构建噪声：根目录 4 个 `build-*.log`、`.acl-reports/`、`.mypy_cache/`、`.ruff_cache/`、`.pytest_cache/`、PyInstaller 中间目录 `build/`、`dist/install-result.txt` 与各处 `__pycache__`。`dist/`（安装包）、`.offline/`（离线缓存）、`output/`（运行数据）与根目录 `config.toml`/`accounts.json`/`licenses.db`/`schedule*` **不动**——前两者重建成本高，后两者是开发模式下的真实运行数据

### 修复
- CI mypy 只多 1 条：CI 是 Python 3.12 + `pip install -e .`（解析到 requests 2.34.2，该版本自带 `py.typed`），本地 `.venv` 是 3.13 + requests 2.32.4（无类型标注）。`backend/zsxq_interactive_crawler.py` 的 `params = {'sort': 'asc', 'count': count, ...}` 被推断为 `dict[str, object]`，在 2.34 下传给 `Session.get(params=...)` 判 `arg-type`，于是 CI 149 / 本地 148。给 `params` 显式标注 `Dict[str, Any]` 后两边均为 148（基线 148 不变）。复现 CI 环境的命令写进 `AGENTS.md` 第 2 节第 3 条，避免下次再从「多 1 条」开始猜
- CI 从引入起 11 次全红，根因两条，都在「干净检出」才暴露：
  ① `--basetemp=.pytest_tmp/base` 的父目录不存在——pytest 只做 `basetemp.mkdir(mode=0o700)`、不带 `parents`，本机有历史目录所以一直没暴露，CI 上 217 个用例卡在 setup 报 `FileNotFoundError [WinError 3]`；`tests/conftest.py` 现在在 collection 阶段先建出 `.pytest_tmp`。
  ② `test_env_isolation.py` 对系统 Python 硬断言 `site.ENABLE_USER_SITE is False`，而 CI 用的是 hosted toolcache 解释器，必然为 True；改为非 venv 环境跳过，同时 CI 改在 `.venv-ci` 里跑用例，让这条隔离守卫在 CI 上仍然真实生效。
  另外 CI 的 pytest 步骤失败时会把末尾 40 行写成 Check 注解并上传 `pytest-log` 产物——此前没有 token 只能看到一个泛化的 `exit code 1`，等于看不到失败原因
- Cookie 坏值不再拖累「平台群同步/账号探测」：`config.toml` 的 `[auth] cookie` 在真实机器上是 16 个字符、没有 `=` 的半截 token，`get_primary_cookie()` 却照样把它排在第一位，导致 `GET /api/groups?include_remote=true` 每次白打一次必然 401 的请求、日志反复出现「获取账号群失败」。现在先用 `_cookie_looks_valid()` 粗判（真 Cookie 必含 `name=value`、长度 ≥20），不像 Cookie 的值不算来源、直接回退账号库；启动时 `_heal_config_cookie()` 再用账号库里的有效登录态加密写回 `config.toml`（留 `config.toml.bak-cookie-<时间戳>` 备份，每进程只做一次，账号库也坏时不动配置）。回归 `tests/test_cookie_fallback_and_sync.py`（7 项）
- 任务日志级别误判：下载完成汇总 `{'failed': 0, ...}` 因为含 `failed` 被写成 ERROR，「采集完成但时间未推进……请检查」因为含「异常」也被写成 ERROR，导致正常跑完的任务把错误日志刷满（今日 22 条 ERROR 里 13 条属此类）。现在带计数的统计行只有计数 > 0 才算错误，「本轮没采到新话题」降为 WARNING。回归 `tests/test_task_log_window.py` 新增 2 项

### 新增
- 限流量化工具 `scripts/diag_rate_limit.py`：只读 `app.log`，输出 1059 事件数（按小时/按来源）、风控簇（间隔 ≤60 秒归簇）、以及每簇首个事件后 60 秒内的本地请求数与后台活动条数，用 `--since` 可切窗口做整改前后对比。口径：只认 `code=1059` 或与风控字样同现的行，端口号之类的普通数字不算。回归 `tests/test_diag_rate_limit.py`（5 项）
- 后台出网任务并发闸（`backend/outbound_queue.py` + `[runtime] max_platform_tasks`，默认 1）：采集/下载列表/图片入库/专栏/精华/收藏补采/话题图片保存这些持续打平台的任务，同时最多跑 N 路；名额在 `_spawn_task_worker` 统一取、`finally` 释放，排队期间任务状态 pending 并写明在等什么，用户可随时停止。`scheduled_cycle` 与导出类不在白名单（前者会派生子任务、限 1 时父子互等会死锁）。设置面板「后台刷新与探测」新增该项并写明调大的后果。回归 `tests/test_outbound_queue_and_favorites.py`（9 项）
- 平台收藏缺失正文可见可补：`GET /api/groups/{group_id}/favorites/missing` 查「平台收藏了、本地没正文」的话题；`POST /api/groups/{group_id}/favorites/fetch-missing` 按正常采集节奏逐条补采（走 crawler 节流，命中冷却整轮等待，1007 跳过、1059 留待下一轮），收藏面板新增提示行与「补采缺失收藏」按钮。不在同步收藏时顺手拉正文——一页 20 条就是 20 次详情请求，必被 1059 拦截
- 账号级 1059 冷却（`backend/rate_limit_guard.py`）：1059 是账号级风控，此前只有图片回填感知（`IMAGE_REFRESH_BLOCK_LIMIT`），采集/下载/收藏/页面探测互不知情。现在任何入口命中 1059 都登记同一份冷却（60→120→300→600 秒递增，连续 3 次成功衰减一档），后台自动请求在冷却期让路、有旧缓存就用旧缓存，用户手动动作不受限。接入点：话题详情刷新、账号群列表、群详情、专栏摘要、平台收藏、账号自我信息；新增只读接口 `GET /api/runtime/rate-limit` 暴露冷却快照。回归 `tests/test_rate_limit_and_partial_failure.py`（8 项）
- 图片刷新重试可中断：`_fetch_topic_image_urls` 的退避从 `time.sleep` 改为 `_wait_or_stop(should_stop=...)`，「停止任务」立即生效；`retry_wait_seconds` 曲线改为 2→5→10→20→30 秒（原来最长 10 秒，10 次重试约 60 秒，等于被拦后继续每 2~10 秒敲一次）
- 图片链接批量回写：一次话题详情刷新拿到的是该话题**全部**图片的新签名，新增 `image_blob_store.update_image_urls_bulk()` 一次性写回，避免同一话题排在轮次外的图片下次还要再刷一次详情
- 页面出网 TTL 缓存：`GET /api/groups/{id}/info`（5 分钟）与 `GET /api/groups/{id}/columns/summary`（10 分钟）走进程内缓存，翻几个群不再是一串即时平台请求；缓存只在内存，页面读路径不写库
- 平台收藏翻页加 3 秒最小间隔；命中冷却按「不完整」处理，保留旧缓存只做增量写入
- 采集任务部分失败可见：`complete_crawl_task` 读 `result['errors']`，>0 时消息追加「⚠️ N 条未入库，可重试」并置 `partial=True`；`store_batch_data` 遇到 `succeeded=false` 不再静默返回「新增 0」，而是计 `errors=1` 并打印平台业务码（空页仍视为正常收敛）
- 授权体系从「本地自签」改为**非对称验签**：激活码 `ZSXQ2.<payload>.<signature>`，RSA-2048 + PKCS#1 v1.5 + SHA-256（纯标准库 `backend/license_signing.py`，不引入新依赖以免破坏离线打包）。客户端只内置公钥（`backend/license_keys.py`），私钥在发行方机器 `secrets/license_private_key.json`（已 gitignore）；签发工具 `scripts/issue_license.py`（`genkey`/`issue`/`verify`/`keys`）。激活时校验签名 + 机器绑定 + 到期日，读状态时对库里的激活码重新验签；旧 v1 激活码（任意 8 字符即可激活）全部失效。导出类 11 个接口挂 `require_export_license` 闸门，打包版默认开启（`ZSXQ_LICENSE_ENFORCE` 可覆盖）。回归 `tests/test_license_signature.py`（18 项）
- 凭据落盘加密：新增 `backend/secret_store.py`，Windows 走 DPAPI（前缀 `dpapi:v1:`，附加应用 entropy）。`config.toml [auth] cookie` 在保存时加密、读取时解密，历史明文在首次 `load_config()` 时就地改写；账号库 `accounts.cookie` 在写入时加密、读取时解密，启动时自动迁移历史明文行。非 Windows 平台明确降级为明文并告警。回归 `tests/test_secret_store.py`（11 项）
- 建立 CI 门禁 `.github/workflows/ci.yml`：后端全量 pytest、ruff、mypy 基线对比；前端 `tsc`/`node --test`/`eslint`；Electron 与构建脚本 `node --test`；`scripts/static_check.py` 全量静态门禁。此前这些检查只写在文档里靠人自觉
- 拆分 `backend/main.py` 的第一步：进程内任务/日志/SSE 状态移到 `backend/runtime_state.py`（只放可变容器与锁，标量仍留 main）；授权域 6 个路由移到 `backend/license_routes.py` 的 `APIRouter`，`static_check.py` 的接口面检查改为同时统计 `@app.*` 与 `@router.*`
- 测试基础设施可在受限环境运行：`tests/conftest.py` 支持 `ZSXQ_TEST_TMP` 覆盖并在系统 TEMP 不可写时回退到仓库内 `.pytest_tmp`；`pytest` 固定 `--basetemp=.pytest_tmp/base`；Node 测试夹具统一走 `scripts/test-fixtures.js`（按进程隔离），不再依赖 `os.tmpdir()`；`logger_config.py` 新增 `ZSXQ_LOG_ENQUEUE`（默认开），测试关闭以免 multiprocessing 命名管道被拒
- 静态规则收紧：ruff 在 E4/E7/E9/F 之外启用 flake8-bugbear（B），据此修掉 5 处「lambda 捕获循环变量」的真实并发隐患与 2 处未使用循环变量；mypy 基线重新实测为 149 条并纳入 CI（只允许下降），`python_version` 调到 3.10（mypy 已不支持 3.9 目标）
- **临时关闭授权体系**（不删除源码）：新增 `ZSXQ_LICENSE_DISABLED`，默认 `1`。关闭时 `get_license_status()` 返回无限长试用（`expires_at=None`、`grace_days_left=9999`），`check_feature_access()` 全部放行，导出不再被拦截；激活接口仍会验签，但状态不参与放行。恢复正式校验设 `ZSXQ_LICENSE_DISABLED=0`（配合 `ZSXQ_LICENSE_ENFORCE`）。回归 `tests/test_license_signature.py` 新增 3 项
- 打包指导文档 `scripts/打包指导.md`：从环境要求、联机/离线/便携三条打包路径、`build-offline.bat` 的环境变量与硬禁网机制、`[1/4]`–`[4/4]` 各步在做什么、安装路径与升级行为、产物清单到常见失败处理（`EPERM`/`EBUSY`、`win-unpacked` 锁文件、`electronDist` 缺失导致的 600s 超时、`patch-nsis` 失败）与出包前检查清单；`AGENTS.md` 1.5 与 `docs/开发指南.md` §8 增加指向，避免操作步骤散落在注释里
- 精华主题与必看专栏：社群详情页新增「只看精华主题」筛选（角标显示本地精华条数）与「采集精华」按钮，走平台 `topics?scope=digests` 逐页拉取（`digested=true` 随常规链路入库，按 `end_time` 翻页、单页不足 20 条即收敛、最多 200 页），平台对该 scope 间歇性返回 1059 时按页退避重试 5 次而不是整轮放弃；新增 `GET /api/groups/{id}/digests`（只读本地库）与 `POST /api/groups/{id}/digests/fetch`（后台任务），群统计新增 `digests_count`。专栏页新增「设置必看专栏」与「必看」筛选——实测平台 `/columns` 对 `scope=must_read` 与任意非法值返回相同全量结果（未知参数被忽略），因此必看只能做本机标记：专栏库幂等迁移出 `is_must_read` 列，重新采集走 upsert 只刷新元数据、保留标记，保存语义为整体覆盖（取消勾选即清除，未采集到的专栏计入 `missing`）；新增 `GET /api/groups/{id}/columns?must_read_only=true` 与 `POST /api/groups/{id}/columns/must-read`。端点、迁移与覆盖语义的回归测试见 `tests/test_digest_and_must_read_columns.py`（8 项）。实测某群精华 `digests_count=12`，用空库跑「采集精华」得到 12 条、逐页 1 页收敛，与平台计数一致；测试群图片入库 48/48 全部成功
- 社群详情页商业版重构：接入 `ProductShell` 统一品牌蓝/Slate 设计令牌，旧三列布局改为「摘要指标 + 浏览筛选 + 六标签工作区（概览/话题/文件与图片/采集设置/统计/任务日志） + 右侧操作区」；顶部只保留返回社群管理、定时任务、搜索话题、刷新列表；右侧按「采集/下载/资源管理」组织——主按钮随本地数据状态切换「获取最新更新」与「首次完整归档」，次按钮「继续采集更早历史」，「更多采集方式」收拢按页数/按时间范围/补采疑似断层/指定话题，「更多下载方式」收拢按时间范围/按下载量/仅更新列表/重试失败/指定文件，图片入库、图片缓存、文件库与话题库重置集中进资源管理；同时为下载任务补齐 `status_filter`、`file_ids` 与 `collect_mode=none`（跳过列表收集）参数
- 社群管理界面重排：顶部标题/筛选/刷新合并为一条工具栏；群组卡片封面改为紧凑 16:9、来源标签叠加在封面左上角，名称/群主/付费状态/话题数/存储占用分层展示，导出与删除操作统一收进卡片底部；网格列数调整为 1/2/3/4 列使卡片更清晰；移除与页面外壳重复的 `min-h-screen`/`container` 容器
- 待入库统计与列表查询走部分索引：`images` 表新增 `idx_images_pending`（`backend/image_blob_store.py` 的 `ensure_image_indexes()`，幂等，随 `migrate_images_columns()` 在打开库时补建，旧库下次打开自动生效）。索引的 `WHERE` 由 `_pending_url_expression()` 与查询同源生成，只覆盖 `image_data IS NULL AND URL 非空 AND blob_skip_at IS NULL` 的行；真实库（7895 张 / 269MB）实测 `count_pending` 19.6ms → 0.09ms、`list_pending_images_recent(50)` 32.5ms → 5.0ms。条件放宽会让计划器退化成索引全扫（反而比不加索引更慢），因此不主动 `ANALYZE`；回归测试见 `tests/test_image_pending_index.py`（6 项）

- 只读探针 `scripts/probe_skipped_topics.py`：验证被 `blob_skip_at` 跳过的图片到底是"平台侧真的取不到"还是被误杀。逐张核对四件事——话题详情里是否仍返回该 `image_id`、库里存的 URL 直连是否还能拿到真图、是否只是 1734 字节防盗链占位图、话题详情是否明确返回 1007/1011；先请求一个已知正常的对照话题确认 Cookie 有效再开始判定，避免把风控当成图片结论。全程 `mode=ro` 打开数据库，不写任何业务表。实测群 `15284248885222` 的 8 张被跳过图：3 个话题返回 1007 确属删除，另 2 个话题本身仍可访问但 `image_id` 已不在详情里、旧签名 URL 只剩占位图——印证"话题可访问 ≠ 这张图还在"。`docs/维护手册.md` §8.1 新增诊断工具表登记该脚本与其他四个只读探针

### 变更
- 视频不再下载、不再入库（v1.0.0 产品决定）：专栏采集跳过视频分支，不再请求 m3u8、不调用
  ffmpeg、不再向 `videos` 表写入；`downloadVideos` 请求字段仅为兼容旧前端保留，传任何值都无效。
  `zsxq_columns_database._insert_video()` 改为 no-op，采集与导入都不会新增视频记录；封面图仍
  按图片缓存落到 images 目录（不写库）。`videos` 表保留为只读，旧库历史行仍可被
  `get_topic_videos()` 读出，因此 ffmpeg 从"必需依赖"降为"可选项"。前端专栏页移除「下载视频」
  勾选、视频列表区块与视频统计，删除确认清单不再列视频；使用手册、README、开发指南同步。
  新增只读清理脚本 `scripts/purge_videos.py`（默认预览，`--apply` 才删 `videos` 行与
  `column_videos/`），登记在 `docs/维护手册.md` §8.1。回归测试见
  `tests/test_columns_video_policy.py`（3 项）
- 图片相关文案与实际行为对齐（不改逻辑，只改表述）：采集设置开关由「采集时保存图片」改为
  「采集完成后自动入库图片（单次最多 300 张）」，说明补上"手动与定时共用、单次上限 300、
  剩余可在资源管理继续、关闭时仅存链接"；采集任务结束且仍有剩余时，日志补一句
  「剩余 X 张，可在「资源管理」继续入库」（群级任务才加，话题级不加）；话题卡片「保存图片」
  的悬停提示补「仅对该话题生效，不受全局开关影响」；「资源管理 → 图片管理」的缓存卡片改为
  「网络缓存 N 张 / X MB」并标注「仅加速，不计入入库」。使用手册 7.1/7.2、参数表与采集中心
  说明同步更新
- 手动「停止」图片入库后不再自动续跑：此前停止只结束本轮，`image_backfill_progress` 仍留
  `state=running`，而启动钩子 `resume_incomplete_image_backfills()` 只认 running，于是
  关掉软件再打开会自己接着拉那几千张图（用户视角是"我没点它怎么自己在跑"）。现在区分两种
  结束方式：`POST /api/tasks/{id}/stop` 对 `image_backfill` 任务写新状态 `state=stopped`
  （`mark_image_backfill_stopped()`，并在任务日志提示"下次启动不会自动续跑"）；崩溃、关窗、
  达上限、Cookie 失效仍是 `running`，下次启动照旧自动续跑。`update_progress()` 的 UPSERT
  用 `CASE` 保证收尾批次写的 `running` 不会把 `stopped` 顶掉；用户再点「图片入库」时
  `mark_running()` 把状态改回 running 并重新计数。回归测试见
  `tests/test_image_backfill_progress.py`（新增 4 项：stopped 不进续跑、update_progress 不覆盖
  stopped、mark_running 清除 stopped、stop 接口只处理图片任务）
- 安装包改为 per-machine：`electron-builder.yml` 的 `nsis.perMachine` 由 `false` 改为 `true`，默认安装目录从 `%LOCALAPPDATA%\Programs\知识星球数据采集器` 变为 `C:\Program Files\知识星球数据采集器`（x64 下由 `$PROGRAMFILES64` 解析，见 `app-builder-lib/templates/nsis/multiUser.nsh`），安装/升级走 UAC 管理员授权，卸载项写 `HKLM`；`assets/installer.nsh` 用 `SHELL_CONTEXT` + `INSTALL_REGISTRY_KEY` 读路径，per-machine 下自动对上无需改动。用户数据仍在 `%APPDATA%\zsxq-crawler-desktop`，不随安装目录变化；只想给当前用户装时用 `--config.nsis.perMachine=false` 单次覆盖，不改配置。`DESKTOP_APP.md` 安装版一节同步改正此前「数据跟随安装目录 / 装到 Program Files 会自动回退」的过时描述
- 开发模式与安装版共用同一份数据目录：`backend/packaged_path.py` 的 `get_data_dir()` 在未收到 `ZSXQ_DATA_DIR` 时回落到 Electron `userData`（Windows 为 `%APPDATA%\zsxq-crawler-desktop`），`electron/main.js` 的 `getDataDir()` 去掉开发模式的仓库根目录分支。此前 `npm run dev`、直接运行后端脚本与安装版各自维护一份互不包含的库，话题、已入库图片与图片入库进度都会分裂。现在三类入口读写同一批库；`npm run dev` 首次启动还会把仓库根目录的旧数据逐项并入 userData——`migrateData` 新增按来源覆盖迁移项列表的能力，仓库根目录排除版本库自带的 `images/` 文档截图，同名 SQLite 仍不会被覆盖，旧目录一律保留。另新增 `tests/conftest.py`，在导入被测模块前把数据目录固定到临时目录，避免 pytest 打开并改写真实 userData（`ensure_ca_bundle()` 会覆盖其中的 `output/cacert.pem`）
- 去掉「商业版」品牌词：侧栏副标题、页脚、窗口标题、原生「关于」窗口、用户协议、授权页与文档统一为「知识星球数据采集器」，界面不再出现「商业版 / 商业版控制台」；授权与合规文件里的产品名同步替换
- 「系统设置」页更名为「调试测试」并重新分工：采集设置、下载设置移入「采集中心」的「采集与下载节奏」区（与创建采集任务的入口放在一起，`CollectionPacingCards`）；开机自启移入「授权与关于」的「系统集成」卡片（勾选即生效，不再依赖设置弹窗保存）；调试测试页只保留连接与运行参数、数据目录、开发者工具三项，并在页首提示新位置。侧栏、顶栏按钮、使用手册与文档同步更新

### 修复
- 平台收藏被「先删后插」硬覆盖：`replace_platform_favorites()` 原来无条件 `DELETE FROM platform_favorites` 再写入本次结果，只要平台回包不完整，本地缓存就被清空。实测取证（2026-12-14 20:44，群 `15284248885222`）：同一群在 11-30 曾同步到 6 条收藏，今天点「同步平台收藏」两次都只写入 1 条、收藏合计 1；直接请求 `/v2/users/self/favorites` 复核，`succeeded=true` 却只返回 1 条，紧接着带 `begin_time` 翻第二页立刻返回 `code=1059`（请求过频），说明平台在限流状态下会给出"成功但被截断"的响应。现在同步逻辑区分「完整收敛」与「被打断」：只有拿到不足一页或空页才算完整，完整时才删除本次未出现的旧条目；被 1059 打断、整页重复或达到翻页上限时只做增量 upsert，并在日志里写明「已保留原有缓存」。另加骤减保护（`PLATFORM_FAVORITE_SHRINK_MIN=3`）：缓存已有 3 条以上时，若本轮条数不到一半，即使判定完整也不删旧条目，只告警；真正清空收藏（空列表 + 空页收敛）仍会清空。回归测试见 `tests/test_favorites_sync_guard.py`（5 项）
- 只读连接在 WAL 库缺少 `-shm` 时打不开，页面会直接 500：`_connect_readonly()` 用 `?mode=ro` 打开后再探一条 `sqlite_master`，失败（`unable to open database file`，常见于应用刚启动、目录只读或文件被其他进程以只读方式占用）则回退到普通连接——同样不跑建表 DDL、只执行查询，不会产生写事务，但读能力不会因此丢掉
- 采集拿到新话题却写不进库：`import_topic_data()` 遇到 `database is locked` 直接回滚放弃，调用方继续处理下一条，结果一次采集报十几条错误、新增为 0。真实复现（2026-12-14 11:59，群 `15284248885222`）：平台第 1 页 20 条里有 1 条新话题，写入时另一路请求正持有同一个 1.4 GB 话题库的写锁，`_upsert_group` 抛 `sqlite3.OperationalError: database is locked`，整条话题回滚，库内最新时间戳仍停在昨天。同进程第二个写连接持锁时 SQLite 会立即返回 locked、不回退到 `busy_timeout` 的 5 秒等待（日志里从拿到响应到报错只有 6 毫秒）。现在 `import_topic_data()` 拆为「重试包装 + 单次尝试」：仅对 locked/busy 类错误按 0.2s 起退避重试，最多 5 次尝试（单次上限 0.5s），任务日志会打出第几次重试；缺 `topic_id` 或其它异常仍立即失败并保留堆栈，不掩盖真正的数据问题。同时 `ZSXQDatabase` 增加进程内初始化缓存：同一路径首次打开后不再重跑几十条 `CREATE TABLE IF NOT EXISTS` 与迁移，避免每个页面请求都用 schema 写锁和采集线程抢库。回归测试见 `tests/test_topic_import_lock_retry.py`（6 项，含第二连接真实持写锁 0.6s 后导入成功、同路径只初始化一次）
- 批量写入的其余写路径补齐同一层锁重试：`store_batch_data()` 里已入库话题的轻量同步（`sync_existing_topic` 的 `UPDATE`）、补录评论、以及整批 `commit`，都会撞上同一个 `database is locked`。现在统一走 `_retry_on_lock()`：最多 5 次尝试、0.2s→0.4s→0.5s 退避，只对锁错误重试，其它异常立即抛出。重试前**不回滚**——整批话题共用一个隐式事务，回滚会把这一批里已经成功写入的话题一起丢掉；而 locked 发生在尚未获得写锁时，事务本身仍是干净的。日志会打「⏳ 话题 N 轻量同步 遇到数据库锁，0.2s 后第 1/4 次重试」。回归测试见 `tests/test_store_batch_lock_retry.py`（4 项，含第二连接持写锁 0.15s 后重试成功）
- 页面侧话题接口改为只读连接，从源头不再和采集线程抢写锁：`ZSXQDatabase(readonly=True)` 以 `mode=ro` 的 URI 打开，跳过全部建表 DDL 与迁移，只设 `busy_timeout`；任何写入都会报 `attempt to write a readonly database`。话题详情 `GET /api/topics/{id}/{group}`、群统计 `GET /api/groups/{id}/stats`、话题列表 `GET /api/groups/{id}/topics`、精华列表、断层分析等只读接口改用该连接。1.43 GB 的库上任何一次意外的写事务都会被放大成秒级占用，只读连接不产生这种窗口。回归测试见 `tests/test_readonly_page_connections.py`（5 项：可读、禁写、不建表、默认可写、`_open_local_topics_db(readonly=True)` 生效）
- 删除缓存相关的三处误导性警告：①「清理图片缓存」原写"此操作不可撤销"、且说"再次浏览会重新下载"——缓存是可重建的加速文件，已入库的图走 BLOB 不会重下，现在改为"只删文件缓存，BLOB 不受影响，已入库直接读本地、未入库的图下次浏览重新下载，随时可重建"；②「重置话题数据库」原只提"话题、评论、标签、收藏及对应图片缓存"，实际会删掉整个话题库、**包括已入库的图片 BLOB**，属于严重低估后果，现在明确写出"本地图片全部消失，需重新采集或补入库"，卡片提示同步改写；③「重置文件数据库」的"清理对应图片缓存"容易被读成只删相关文件，实际会清空该群整个 images 缓存目录，改为"清空该群图片文件缓存（其他群组不受影响）"。另把「资源管理 → 图片管理」的「入库记录」改为「已入库 N 张 / 共 M 张，其余为链接」——原值取的是 `total`（含未入库的链接），与标签"入库"不符。使用手册新增"三类删除的边界"说明
- 跳过标记写库失败被当成"已跳过"，日志虚报跳过数并让死链反复重跑：`mark_images_unrecoverable()` 原先把「SQLite 写失败」和「本来就没有待标记的行」都返回 `0`，调用方照样 `skipped += 1`。实测群 `15284248885222` 一轮日志报「已处理 326，入库 2，跳过 324」，库里只有 169 行 `blob_skip_at`——被算作跳过的图仍留在待入库集合，下一轮会把已确认的死链再请求一遍，白耗配额并再次触发 1059 风控。现在返回值改为三态：`>=0` 成功（值即受影响行数）、`SKIP_MARK_FAILED(-1)` 写库失败；`mark_images_unrecoverable()` 内部对 `database is locked` 做 0/0.2/0.5/1.0s 有界重试（同进程抢写锁时 SQLite 立即返回 locked，`busy_timeout` 不生效），仍失败则回滚并报 -1。调用方（`backend/main.py` 的入库任务与 `scripts/run_image_backfill.py`）只有成功才计 `deleted_skipped`/`missing_skipped`，失败计入 `failed` 并打「跳过标记写库失败（数据库被占用）」日志，图片保留待入库下次重试。入库连接补 `timeout=30` 与 `tune_sqlite_conn()`（WAL + busy_timeout 5000ms）。回归测试见 `tests/test_image_skip_mark_persistence.py`（6 项，含第二连接持写锁时必须是 -1 且不落库）
- 安装版整页图片全白（开发模式正常）：打包版前端由 `startStaticServer()` 在随机端口提供，而图片全部来自 `http://127.0.0.1:<backendPort>`，属**不同源**；`electron/security.js` 的 CSP 只写了 `img-src 'self' data: blob: https:`，浏览器在发起请求前就拦掉所有 `<img>`——接口全 200、控制台报 `violates ... img-src`、后端日志收不到任何图片请求。现在 `img-src` 显式带上后端源（生产 `http://127.0.0.1:<backendPort>` / `http://localhost:<backendPort>`，开发 `http://127.0.0.1:*`），`electron/security.test.js` 补断言；已用同款 CSP 探针页复现前后差异（`naturalWidth` 0 → 1080）
- 开机自启「菜单勾着但设置里没勾、开机也不启动」：状态原先寄生在「当前 exe 路径对应的系统注册项」上，`getLoginItemSettings()` 按路径匹配，复制/换版本/换目录必失配；注册项一旦指向临时副本，重启后那条路径就不是用户实际使用的程序。新增 `electron/auto-launch.js` 作为唯一状态机：用户意图持久化到 `<userData>/desktop-preferences.json` 的 `autoLaunch`，每次启动 `sync()` 把系统启动项**重新对齐到当前 exe**（portable 用 `PORTABLE_EXECUTABLE_FILE`，避免注册临时解包副本），开发模式与 `%TEMP%` 下的临时副本一律拒写并返回原因；菜单项、IPC 与界面共用同一份 `{supported, reason, enabled, path}` 状态，菜单在不可用环境置灰。回归测试见 `electron/auto-launch.test.js`（6 项）
- 采集/下载设置弹窗高度超出窗口，「保存」按钮点不到：`CrawlSettingsDialog`、`DownloadSettingsDialog` 的 `DialogContent` 加 `max-h-[calc(100dvh-2rem)]` 并改成 `grid-rows-[auto_minmax(0,1fr)_auto]`（基础类是 grid，不能用 flex 行），中段内容 `min-h-0 overflow-y-auto`，窗口 718×763 下弹窗上下各留 16px、页脚按钮完整可见
- 开机自启在临时目录里被误判成「不可用」：装到 `%TEMP%` 下的副本（E2E 安装、解包目录）现在可以正常勾选，只在卡片上标注「目录被清理后会失效，建议安装到固定目录」；`ephemeral` 从 `reason` 降级为 `warning`，dev 模式与非 Windows/macOS 仍然禁用
- 机器码复制失败：打包环境的 `navigator.clipboard` 常被权限策略拒绝（页面由随机端口静态服务提供）。新增 `copy-text` IPC（主进程 `clipboard.writeText` 并读回校验），前端按「主进程 → 浏览器剪贴板 → `execCommand`」三级回退，全部失败才提示手动 Ctrl+C
- 「激活码从哪来」在产品里没有说明：授权页补「激活码怎么来」三步（复制机器码 → 发给销售方按机器码签发 → 填激活码激活），机器码卡片说明改为「复制后发给销售方换取激活码」，并提示换机器/重装系统后机器码会变
- 图片入库把系统级瞬时故障当成单图失败，导致可救回的图片被永久钉死：旧实现里任何「没拿到图」都落到默认的 `mark_image_failure(mark_skip=True)`，累计 3 次就写 `blob_skip_at`，于是网络抖动、限流、5xx 也会把图片判成不可恢复。真实取证显示一轮 60 次失败对应的图片事后重放，结果全是「`deleted(1007)`」或「下载成功」——当轮失败来自系统级瞬时故障而非坏图。现在按能否自愈分三类严格区分：
  1. **内容级不可恢复**（`1007` 话题已删、`1011` 作者被拉黑、刷新成功但详情里已无此图）：立即 `mark_images_unrecoverable()` 写 `blob_skip_at`；
  2. **平台临时风控**（`code=1059`）：新增 `mark_image_failure(..., mark_skip=False)`，只累计 `blob_fail_count` 用于观测与熔断，**绝不写 `blob_skip_at`**；同话题累计到 `IMAGE_REFRESH_BLOCK_LIMIT` 熔断长休眠后继续；
  3. **系统级临时故障**（连接异常/超时、HTTP `408/425/429`、`5xx`、坏 JSON、HTTP 200 但缺 `topic` 被拦截页顶替）：`_fetch_topic_image_urls` 拆为外层退避重试 + `_fetch_topic_image_urls_once`，单次刷新内最多重试 `GLOBAL_API_MAX_RETRIES` 次，耗尽返回新状态 `transient`，调用方同样只计数不判死。
  只有拿到**明确 API 应答**的内容级失败（明确 4xx + 业务码）才走默认 `mark_skip=True`，累计到 `IMAGE_FAIL_MARK_LIMIT` 才跳过；下载成功时 `store_image()` 会把 `blob_fail_count` 清零，风控恢复后可正常入库。`backend/main.py` 与独立入库脚本的策略已对齐。回归测试见 `tests/test_image_failure_counting.py`（5 项）、`tests/test_image_transient_failure.py`（5 项）、`tests/test_image_refresh_transient.py`（6 项）、`tests/test_image_refresh_errors.py`（新增 3 项期望），实测真实群 `15284248885222` 继续入库时失败数由 60 降为 0，`blob_skip_at` 误写 0
- 话题入库半成品被算作成功：`import_topic_data` 新增 `atomic` 参数，`atomic=True` 时走 `SAVEPOINT`/`ROLLBACK` 整体回滚，`store_batch_data` 改为原子导入并把失败计入 `stats['errors']`，避免「话题写到一半失败、统计却报成功」。回归测试见 `tests/test_topic_import_atomicity.py`（5 项）
- 采集/下载参数链路六项缺陷（按优先级逐条修复，均附回归测试 `tests/test_task_params_and_download_fixes.py` 16 项与 `frontend/tests/download-params.test.mjs` 4 项）：
  1. **参数不落库**（P0）：`create_task()` 此前只记录 `type/description/group_id`，重启后无法回答「上次用的是 7 天还是 30 天」。新增 `backend/task_params_store.py` 与配置库 `task_params` 表（`task_id/task_type/group_id/group_ids/params_json/created_at`，UPSERT + 只保留最近 2000 条），`create_task()` 新增 `params` 参数并在锁外写库；全部采集/下载/导出/图片入库端点改为传 `params=request.model_dump()`。`GET /api/tasks/{id}` 在内存无记录时回落该表（`status` 由日志元数据兜底），任务历史接口新增 `has_params`，清理历史日志时同步删除参数行。实测创建下载任务后可在 `task_params` 表查到完整参数，清空 `current_tasks` 模拟重启仍能读回
  2. **`skipped` 漏统计**（P0）：实测某群 831 个文件中 `completed 143 / failed 323 / skipped 365`，统计 SQL 只数 `completed/pending/failed`，导致三类之和 466 ≠ 总数 831。现在 `skipped` 计入 `downloaded` 并单独暴露 `skipped` 字段，实测三类之和已等于总数
  3. **同一「文件已存在」两套状态**（P0）：单文件下载写 `completed`、批量下载写 `skipped`。批量路径改为与单文件一致写 `completed` 并补 `local_path`（`COALESCE(NULLIF(local_path,''), ?)`），消除口径分裂
  4. **下载节流双重等待**（P1）：`download_file()` 成功时自己调用 `_apply_download_intervals()` 睡一次，调用方 `download_files_from_database` 再 `check_long_delay()+download_delay()` 睡第二次，实际等待翻倍。现删除内部休眠与 `_apply_download_intervals`，节流只由调用方执行一次；`files_per_batch` 并入 `check_long_delay()` 的触发判定（与 `long_delay_interval` 取较严者），不再被忽略
  5. **「设置 → 下载器设置」对 Web 下载无效**（P1）：原实现只改内存单例、不写任何配置，重启即丢，且 `long_delay_min/max` 仅被 CLI 打印用到。现在下载节奏统一进入 `config.toml [crawl]`（新增 `download_interval_min/max`、`download_files_per_batch`，含范围校验与区间颠倒回退），`GET/POST /api/settings/downloader` 读写该段并同步常驻实例；`ZSXQFileDownloader.__init__` 在未显式传参时从配置回落，去掉 60/180/180/300 的硬编码兜底与「只传 min 才启用随机」的旧判断；补齐 `long_delay_min/max` 属性（原先 `adjust_settings` 引用未定义属性会抛 `AttributeError`）；社群详情页挂载时从后端同步这些值，避免页面硬编码 15/30/30/60 作为显式参数覆盖配置
  6. **前端真值判断丢参数 + 非法时间静默降级**（P2）：`api.ts` 的 `if (timeRange.lastDays)` 等真值判断会丢掉 `0`/空串，且只判断 `downloadIntervalMin` 却连带上送 `long_sleep_interval_min/max`（只传一半时上限被 `JSON.stringify` 丢弃），全部改为 `!== undefined` 并按字段独立判断；`CrawlTimeRangeRequest` 增加 `startTime/endTime` 格式校验，非法格式直接 422 而不是静默退化成「最近 30 天」（后台线程也补了明确失败分支）
- 每次点击群组都要先「加载群组请稍后」：社群详情页原先只靠 `GET /api/groups` 拿群信息，而该接口必须先做账号群组探测；Cookie 失效时一次探测要 1~10s，于是点进任何社群都先卡一段空白。现在改为**本地优先**：新增 `GET /api/groups/{id}/meta`（读 `group_meta.json` + 本地话题库，实测 **28ms**）与 `GET /api/groups?include_remote=false`（纯本地目录群，实测 **58ms**，不遍历目录统计占用），详情页与社群列表先渲染本地快照再异步补齐网络数据；本地快照已渲染时，网络侧失败只写日志、不再整页报错或无限重试。完整列表冷启动仍为 1611ms（2 个失效 Cookie 各一次探测），但界面不再等待它。同时社群管理页从详情页返回时（`focus`/`visibilitychange` 触发的周期刷新）不再整页切回「正在加载群组列表...」全屏 spinner，改为静默刷新；网络侧返回空列表或抛错时保留当前已渲染的卡片，避免「点进群再返回首页又白屏一次」
- 话题列表上方「打印」与「打印 PDF」统一改为「导出」：话题卡片勾选框、范围选择栏、导出按钮与错误提示全部改写，`Printer` 图标换成 `FileText`；导出行为本身不变（仍可选 PDF / Word、选中/前 N/全部、是否含评论与图片），使用手册相关表述同步更新
- 首页群组列表冷启动要等多次网络往返：`GET /api/groups` 与账号群组检测此前各自 `force_refresh` 探测同一个 Cookie，Cookie 失效时每个探测都要等 1~10s，多个账号再顺序累加（实测冷启动 3852ms）。现在两者共用 `_groups_fetch_cache` 的按 Cookie 分桶结果（成功 60s、失败负缓存 30s、`force_refresh` 直通、账号增删/重登时清空），同一 Cookie 只发一次请求；账号探测改为 `ThreadPoolExecutor` 并发（`ACCOUNT_DETECT_MAX_WORKERS`=4），结果仍按账号顺序合并以保持「同群归属靠前账号」的语义。同一失效账号场景下冷启动降至 1557ms（2 个失效 Cookie 各一次 1.5s 往返），热请求 38ms；新增 `tests/test_groups_fetch_cache.py`（7 项，覆盖缓存共用、失败负缓存、`force_refresh`/清空绕过、并发探测与归属顺序）
- 账号识别误报「未知错误」且失效 Cookie 被当作可用：`fetch_groups_from_api` 在 `raise_for_status()` 处先抛错，同时失败分支只读 `error_message`，而官方 401 响应只给 `code`/`error`（无 `error_message`），于是把 `GET /v2/groups` 的失败一律显示成「API返回失败: 未知错误」，无法区分 Cookie 失效、风控与服务端异常。现在先解析响应体再判断状态码，错误信息按 `error_message → error → message → info.message` 依次回退并带上 `code`（实测失效 Cookie 输出 `code=401, Unauthorized`）。同时 `build_account_group_detection` 不再静默跳过失败账号，改为记录账号与原因并标记失效；`_fallback_cookie_from_accounts` 跳过这些失效账号并优先取最新账号，避免把过期登录态发给采集任务；`/api/groups` 的降级告警按「原因变化」去重（首页周期刷新不再刷屏），401/403 额外给出「重新登录」与「降低频率」的处理建议。新增 `tests/test_account_group_detect.py`（7 项，覆盖错误信息提取、失效账号隔离、降噪与恢复）
- 旧版 `schedule.toml` 缺字段无法察觉：老版本写出的配置文件缺少后来新增的 `runs_per_window`、`keep_logs` 等键，读取时虽有默认值兜底，但磁盘上看不到该配置，用户无法判断是否生效。现在 `load_schedule_settings` 检测缺失键并回写一份完整配置（已有值原样保留、操作幂等），首次运行无配置文件时也直接生成完整版本；新增 `tests/test_schedule_config_backfill.py`（5 项，覆盖旧文件补全、幂等、缺失文件初始化、损坏文件回退、越界值收敛）
- 安装器双击后窗口闪退（退出码 2、没有任何提示）：两处独立的 fail-closed 分支把「正常情况」误判成致命错误。①`assets/installer.nsh` 的 `customCheckAppRunning` 里，`${if} ${FileExists} "$ZsxqAppPath"` 块结束后直接落到 `zsxq_abort_upgrade:` 标签，于是**目标目录里没有应用 exe 时**（新装、旧目录被清理、注册表残留）立刻 `SetErrorLevel 2 / Quit`；②`scripts/patch-nsis.js` 给 `installUtil.nsh` 注入的 `DoesNotExist:` 分支用了 `SetErrors`，而它表示「没有旧卸载器文件可运行」（首次安装的常态），遗留的错误标志穿过 `Goto` 让 `handleUninstallResult` 的 `IfErrors` 走进 `SetErrorLevel 2 / Quit`。前者补 `Goto zsxq_running_check_done` 跳过中止标签，后者改为 `ClearErrors` 并把旧版注入的 `SetErrors` 幂等归一化。已用真实安装器覆盖 5 种注册表状态（全新/正常覆盖/旧目录已删/`InstallLocation` 为空/卸载器文件缺失）全部 `exit=0` 且落盘 81~82 个文件；新增 `installer.nsh` 源码级回归测试（已确认对缺陷版失败、对修复版通过），并修正 `patch-nsis.test.js` 中仍在断言 `IfErrors 0 +3` 的过时用例
- 下载文件名可越出下载目录并互相覆盖：远端文件名（含 `content-disposition` 返回值）此前只做字符白名单过滤，`..` 能完整通过，`os.path.join(dir, '..')` 会把下载与 `.part` 临时文件写到下载目录之外；`CON`/`NUL`/`aux.txt` 等 Windows 保留名、以点或空格结尾、超长名字会直接 `OSError`；同一群内两个不同文件同名时先命中「已存在且大小一致」分支被误跳过，大小不同则互相覆盖。新增 `backend/download_paths.py` 统一「只取 basename + 白名单 + 保留名转义 + 首尾点空格清理 + 保留扩展名截断 + 真实路径越界校验」，下载器、单文件任务、状态查询共用同一套规则；同名冲突追加 `__<file_id>` 后缀；数据库已登记且仍在下载目录内的 `local_path` 优先沿用，升级后不会把已有文件当成缺失重新下载
- 首页群组列表会长时间卡住整个后端：`GET /api/groups` 每次请求都 `force_refresh` 重新扫描目录，并对每个群 `os.walk` 整棵目录统计占用（图片 BLOB、视频、下载文件），且直接跑在事件循环上。现在目录索引按 `LOCAL_GROUPS_CACHE_TTL`（默认 15 秒）缓存、占用统计按 `GROUP_STORAGE_CACHE_TTL`（默认 60 秒）缓存，任务结束/删除群/重置数据时主动失效；同时把 87 个不含 `await` 的路由处理函数改为同步 `def`，由 FastAPI 线程池执行，SQLite 与文件 IO 不再阻塞事件循环（`get_groups`、`get_group_topics`、图片 BLOB/本地图片读取等）
- 任务汇总行被误判为错误：`_infer_task_log_level` 按关键字猜级别，图片/话题入库的正常收尾行「已处理 50，入库 50，失败 0」含「失败」二字被写成 ERROR，错误日志文件与面板筛选因此混入成功任务。现在先抽取「失败/错误 N」的计数，只有数量大于 0 才判错误；`异常`、`❌`、`failed`、`error`、`traceback` 仍直接判错误，无计数的「失败」字样按错误处理，避免漏报
- 长跑后任务状态与日志只增不减：`task_logs` 无上限累积、`current_tasks` 完成后从不清空，配合内存日志窗口会让 SSE 与日志入口一起变慢。现在单任务内存日志保留尾部 `TASK_LOG_MEMORY_LIMIT`（默认 2000 条，完整日志仍落盘），裁剪偏移记录在 `task_log_offsets` 中以保证 SSE 事件序号连续；终态任务只保留最近 `MAX_RETAINED_FINISHED_TASKS`（默认 200）条，历史日志仍按磁盘恢复；启动恢复也只载入每个任务最后 2000 条并保留真实总条数
- 群组到期状态静默失效：`get_groups` 里用 `datetime.fromisoformat(...) - datetime.now(timezone.utc)`，接口返回不带时区的时间时抛 `TypeError`，被 `except Exception: pass` 吞掉，`status` 永远是 `None`，卡片上的「即将到期/已过期」不再出现。现在 naive 时间统一按 UTC 解释，只捕获 `TypeError`/`ValueError` 并写 `log_warning`，便于定位
- 构建不可复现：`pyproject.toml` 未声明 `certifi`/`starlette`/`httpx`，测试与静态检查工具全装在本机全局 site-packages（`.venv` 开启了 `include-system-site-packages`），干净机器上跑不了 `pytest`、`ruff`；后端打包脚本也不跑任何后端测试。现在补齐运行时与 `[dependency-groups] dev`（pytest/pytest-asyncio/pytest-cov/ruff/mypy/pyinstaller/httpx）并写入 `[tool.pytest.ini_options]`、`[tool.ruff]`、`[tool.mypy]`；`scripts/build-backend.{sh,bat}` 在打包前执行 `pytest tests -q` 与 `ruff check .`；`fastapi/starlette/pydantic` 加上上界，避免一次 `uv lock` 顺带升到未验证的大版本
- 仓库卫生：`.gitignore` 补 `.coverage*`、`.ruff_cache/`、`.mypy_cache/`、`.pytest_cache/`、`opencode.json(c)`、`.env`；移除已失效的 `frontend/tailwind.config.js`（Tailwind v4 只用 `@theme`，`components.json` 里 `config` 为空，该文件不再被读取）
- 应用内使用手册：新增 `/manual` 页面（`frontend/src/lib/manual-content.ts` 为内容源、`frontend/src/components/ManualPageShell.tsx` 渲染），共 14 章，覆盖安装、账号配置、七个导航入口、社群详情六标签、五种采集模式、文件下载与节奏、图片入库、定时采集、导入导出、采集参数范围、数据目录与备份、MCP、桌面菜单与托盘、常见故障。入口有三处：左侧导航「使用手册」、页脚链接、原生菜单 `Help → 使用手册`。页面随 Next.js 静态导出进入 `frontend/out/manual/`，再由 `electron-builder.yml` 的 `frontend/out/**/*` 打包进 `app.asar`，因此**离线可用且随 exe 分发**（已实测从 `dist/win-unpacked/resources/app.asar` 提取出 `frontend/out/manual/index.html` 且正文完整）。同步把 `/manual` 加入 `electron/security.js` 的路由白名单与 `electron/preload.js` 的 `onNavigate` 过滤，并补充 `electron/security.test.js` 断言（含 `?query` 被拒绝的用例）；新增 `docs/使用手册.md` 作为可版本化的目录索引与维护说明
- 话题导出支持 Word(.docx) 与图片内嵌：新增 `backend/zsxq_docx_exporter.py`（`build_topics_docx`），「打印 PDF」入口升级为「导出话题文档」，可选择 **PDF / Word(.docx)** 两种格式。Word 可把话题正文、问答、评论与图片一并写入同一份文档，单文件离线可读。图片解析走新增的 `_topic_image_bytes_resolver`：**优先读三库（话题/文件/专栏）的 SQLite BLOB**，未入库时才回退远程下载并复用 `image_cache_manager` 的本地缓存——既不受平台图片签名过期影响，也避免和采集任务重复下载。图片缺失或格式损坏只跳过该图，不影响其余内容；PDF 路径保持原有纯文本行为不变。`TopicsPdfExportRequest` 新增 `format`（`pdf`/`docx`）与 `include_images` 字段，两个导出端点（同步 + 后台任务）共用 `_build_export_document` 以避免两份循环逻辑漂移；任务结果新增 `format` 键，下载端点按扩展名返回正确的 `media_type`。新增 `python-docx>=1.1.0` 依赖与 `tests/test_docx_export.py`（10 项，覆盖 BLOB 优先、远程回退、图片损坏容错、无图模式、格式路由）
- `.venv` 未与全局 site-packages 隔离：该环境由 `virtualenv` 创建且 `pyvenv.cfg` 写着 `include-system-site-packages = true`，于是本机全局装的 `pandas`/`PySide6`/`cantools`/`ida-pro-mcp` 等无关包混进 `sys.path`——`sys.path` 里出现两条 site-packages，`import tomli` 实际命中的是全局包（`.venv` 自己并没有），本机全绿的测试在干净机器上会装不上。已把该开关改为 `false`（`python -m venv --clear` 与 `uv venv` 默认都是 `false`，已实测）；并新增 `tests/test_env_isolation.py` 三条守卫（`site.ENABLE_USER_SITE` 必须为 `False`、`sys.path` 只能有一条 site-packages、`pyvenv.cfg` 不得含 `include-system-site-packages = true`），注入全局包时可复现失败。`docs/开发指南.md` 增加「4.0 虚拟环境」小节，说明推荐用 `uv venv` 创建、以及如何自检与修好被污染的环境；核对 `.venv` 现有 47 个包与 `uv.lock` 完全一致，无 lock 之外的残留
- 社群详情页响应式错位：六标签工作区标签栏原用 `inline-flex` 基类，Tailwind 中 `inline-flex` 排在 `grid` 之后生效，导致窄屏 390px 下六个标签挤在一行、文字互相重叠；`TabsList` 基类改为 `flex` 并把标签网格设为窄屏 3 列、`2xl` 起 6 列，中等宽度顶栏动作区改为可换行，实测 390/768/900/1024/1280/1440/1536/1600 宽度均无横向溢出、无标签重叠、无文字裁切
- 空文件库统计接口 404：群组尚未建立文件数据库时 `GET /api/files/stats/{groupId}` 直接抛 404，社群详情页「文件记录/已下载/待下载」加载报错；改为返回 `database_stats: {}` 与全 0 的 `download_stats`，前端按 0 展示
- 保存采集设置等读请求被图片入库冻住：三库默认 `journal_mode=delete`，图片入库批量写大 BLOB 时独占锁，把事件循环上的话题详情等读请求冻结 6~16 秒，保存设置在界面上一路转圈；现统一 `PRAGMA journal_mode=WAL` + `busy_timeout=5000`（`tune_sqlite_conn`，三库初始化与 `migrate_images_columns` 时生效，WAL 持久化在库文件上），实测写入 200×256KB BLOB 期间读请求零阻塞；前端采集设置读写加 20 秒超时，后端无响应时明确报错而不是无限转圈
- 采集节奏统一跟随系统设置：新增 `backend/crawl_pacing.py` 作为「系统设置 → 采集设置」的唯一出处（默认值 `CRAWL_SETTING_DEFAULTS`、范围 `CRAWL_SETTING_LIMITS`、每次调用重新读取 `config.toml`），话题与评论翻页、文件列表/下载链接、图片入库全部按配置的请求间隔与长休眠执行——此前评论翻页固定 `sleep(1)`、历史爬取在配置区间上再加 1~2 秒、图片入库用固定的 0.6 秒链接刷新间隔且不受面板控制；图片/文件任务按 20 请求折算 1 页，面板与 `/api/settings/crawl` 校验共用同一份范围，改设置无需重启
- 图片入库不再被历史积压和熔断拖死：待入库列表改为按所属话题 `create_time` 倒序（`list_pending_images_recent`，游标 `(create_time, image_id)`），新话题图片先入库，不再排在数千张历史死链之后；连续抓取失败/连续风控拦截由「整任务中止」改为「按系统设置长休眠后继续」（最多冷却 3 次，之后保留已入库进度正常结束，剩余留待下次）；采集后自动触发单次上限 300 张，手动触发仍不限量
- 轻量同步限定时间窗口：原方案对增量采集到的全部已入库话题都做图片/评论计数同步，库里话题一多就会每轮回扫历史；现只同步最近 N 天内的话题（默认 5 天，`config.toml` 的 `[crawl] light_sync_days`，范围 1~365，系统设置 → 采集设置可改），窗口外的话题完全跳过、连图片也不动。新增 `get_light_sync_days()` 与 `store_batch_data(light_sync_days=...)`，日志区分「跳过入库」与「超出窗口跳过」
- 增量采集重复核查已入库话题：`crawl_latest_until_complete` 遇到整页已存在时仍整页重导，且对评论数 >8 的话题逐个重抓评论，每轮都白跑一遍请求；改为「同 id 直接跳过」——已入库话题不再重写正文/点赞，只同步 `comments_count` 与 payload 内嵌评论（零额外请求），评论数增长才补抓完整评论；图片仍按 payload upsert，保证新增图片与过期签名链接继续跟随话题同步入库。新增 `ZSXQDatabase.sync_existing_topic()`，`store_batch_data()` 增加 `light_sync` 开关，手动历史爬取仍走完整导入
- 图片入库反复检测已判定不可恢复的图片：`blob_skip_at` 原先只在 7 天后才复查、普通失败完全不标记，导致每轮采集后都要把同一批死图再查一遍；改为永久跳过（待入库查询 `skip_marked=True`），失败按 `IMAGE_FAIL_MARK_LIMIT`（默认 3 次）累计后标记，风控拦截（code 1059）不计入失败次数、老库无 `topic_id` 不再误判为「话题已删除」；图片入库面板新增「重试跳过图片」入口（`POST /api/groups/{groupId}/images/retry-skipped`）清零 `blob_skip_at`/`blob_fail_count` 后重新入队
- 安装时"程序未关闭"弹框（升级安装真正根因）：覆盖安装时新安装器会提取并运行机器上**旧版本安装的卸载器**，该旧二进制不含新修复，其内置的中文进程名检测会误判并弹框；V6 patch 在读取旧卸载器路径后强制置空，使 `uninstallOldVersion` 走"无旧版本"早退路径，跳过旧卸载器直接覆盖安装（新安装器会重写注册表与快捷方式）
- 安装器升级卡死修复：V3 patch 把旧卸载器失败时的 `Return` 误改成 `Goto OneMoreAttempt`，导致重试循环无限执行、安装卡死；V5 改为超过 5 次即 `Return`（放弃旧卸载器继续安装），并移除因此未使用的标签避免编译警告
- 安装器 appCannotBeClosed 弹框彻底修复：真正的弹框来源有两处——`extractAppPackage.nsh` 的 CopyFiles 文件占用重试、`installUtil.nsh` 的旧卸载器执行失败重试；`scripts/patch-nsis.js` 升级到 V3，把这三处弹框全部移除并消除未使用标签编译警告
- 安装器彻底禁用内置进程检测弹框：electron-builder 内置 `CHECK_APP_RUNNING` 对中文进程名误判、弹出"无法关闭请手动关闭"阻塞安装；新增 `scripts/patch-nsis.js` 在打包前幂等 patch 模板将该宏置空，进程清理由 `assets/installer.nsh` 的 `preInit`/`customCheckAppRunning` 无条件 taskkill 完成
- 安装器强制关闭运行中程序：安装时不再因"应用或后端仍在运行"直接弹框中止；安装前用 taskkill /F /T 强制关闭应用主进程（含子进程树）与 zsxq-backend.exe，仅在确实无法关闭时才提示用户手动处理
- 数据同步同类问题全面修复（三批）：
  - 专栏增量模式不再跳过已采集文章，改为刷新正文/评论/统计等内容（仍跳过已下载文件/视频以保留效率）
  - 增量历史爬取在到达"无新话题+不足一页"收敛点前先刷新本页已有话题，避免正文/评论/图片变化丢失
  - 文件收集不再把已存在文件从响应中剔除，改由 import_file_response 对整页 upsert 刷新元数据与关联话题内容，仅在收敛点停止翻页
  - 专栏库文件/视频写入改为 INSERT OR IGNORE + UPDATE 只刷新元数据，避免抹掉下载状态/本地路径导致已下载项回到待下载
  - 文件库话题正文改为先删后插，确保正文编辑能同步；新增 db_unique_index 模块，初始化时清理历史重复行并建唯一索引（talks/likes/topic_files 等 15 张表），使 INSERT OR IGNORE/REPLACE 真正生效
  - 图片入库：待入库列表改为按 image_id 游标分页并稳定排序，避免持续失败图片导致任务死循环、群锁永久占用、后续批次全部漏入库；线程创建失败时释放群锁；缓存 0 字节/HTML 错误页不再入库，已有错误 BLOB 在迁移时清空以便重采；读取与下载均加图片签名校验
- 图片入库同类问题：文件库（zsxq_file_database）与专栏库（zsxq_columns_database）写入图片元数据时仍用 `INSERT OR REPLACE`，重新导入数据（如重复采集文件/专栏）会把已入库的图片 BLOB 抹掉，导致图片退回"未入库"状态；两处改为 `ON CONFLICT DO UPDATE` 只更新元数据列、保留 BLOB，与话题库行为一致
- 获取最新记录不更新已有话题：爬虫原先只按 `topic_id` 判断话题是否已存在，整页已存在就直接返回、已存在话题被完全跳过，导致正文编辑、评论/点赞变化、新增图片等修改永远无法同步到数据库；改为对已存在话题也整页重新导入（`INSERT OR REPLACE` 幂等更新），同时保留"整页已存在则停止翻页"的收敛逻辑（该策略后续再调整为同 id 跳过重复导入、只同步图片与评论计数，见本节首条）
- 任务所属社群补全：为文件收集/下载/单文件下载/PDF 导出任务补传 group_id，任务列表「所属社群」列不再为空；暂停中的任务计入活跃任务集合，避免暂停期间执行数据导入等操作引发冲突
- 功能板块归位：将社群管理页顶栏的导入/导出/导入报告/删除全部迁移到数据中心（DataOperations），定时采集迁移到采集中心；社群管理只保留刷新本地群与群卡片操作，删除重复按钮与相关状态对话框
- 控制台导航重构：修复新版"快速采集"与"社群管理"死链问题；快速采集改为内联社群选择并直接调用采集 API；新增 `/groups` 社群管理列表页与 `/group` 单群详情页；`/` 重定向到 `/console` 并删除旧版工作台组件（CrawlPanel/FilePanel/DataPanel/ConfigPanel）；账号页改用商业版外壳；Electron 启动直达 `/console`
- 话题内容本地化展示：修复雪花图 ID 精度丢失导致已入库图片无法显示的问题（后端 image_id 统一转字符串、前端禁止 Number 转换）；图片展示改为仅使用数据库已入库 BLOB，未入库显示占位而不再回退远程代理；新增问答图片入库与归属类型（owner_type）隔离，问答话题的提问/回答图片可正常展示；修复评论图片导入使用 INSERT OR REPLACE 抹掉已入库 BLOB 的问题；专栏文章图片列表改用本地 BLOB 展示
- 定时采集认证失败处理：HTTP 401/403 立即中止任务而不再无意义重试 10 次；失败任务不再被误标为「完成」并计入成功次数；失败后回滚本时段计数、保留重试机会；定时任务强制刷新账号检测缓存，避免启动时 DNS 故障留下失效 Cookie 映射；手动触发不再污染定时统计；误导性的「停止获取」文案改为明确的认证失败提示
- 任务时间与历史日志：任务新增 started_at 字段，概览页「最近任务」展示真实开始时间（回退到创建时间）；任务面板新增「历史日志」入口，可查看已完成/失败/停止任务的完整历史日志，并提供「清除历史日志」选项（保留运行中/等待中任务的日志）
- 任务列表增强：展示任务所属社群（单群显示群名、多群显示汇总文案）；新增暂停/继续/停止操作图标，运行中任务点击图标可暂停并在检查点阻塞等待，暂停后再次点击可继续执行，图标随状态切换；后端引入 task_pause_events 实现真实暂停/继续 API
- 数据目录一键打开：侧边栏与数据中心页的「数据目录」改为可点击入口，复用 Electron `openLocalDatabaseFolder` 用资源管理器打开 `output/databases` 子目录
- 合规与品牌收尾：新增开源许可证合规审查、依赖授权审计、闭源分发边界、高保真视觉稿、品牌规范等文档；新增随包 `THIRD_PARTY_NOTICES.md`；新增品牌图标（ico/icns/png）并统一应用到安装包、窗口、托盘与 Favicon
- 用户协议与隐私政策：新增 `/terms`、`/privacy`、`/licenses-notice` 三个页面，入口覆盖应用页脚与原生「关于」弹窗/Help 菜单
- 群详情组件拆分：将概览、文件与图片、采集设置、统计四个内联 Tab 抽为独立组件，降低主页面体积
- 授权功能预留：新增本地授权状态管理、机器码、激活/注销/刷新接口，前端授权页接入后端状态并展示功能范围；全局顶部显示授权徽标与试用/到期提醒
- 商业版 UI 第一阶段：新增统一 App Shell（侧边导航、顶栏、底部状态栏）、概览页、采集中心、数据中心、系统设置页与授权页；主界面重构为“工作台”布局，统一统计卡与功能面板样式；群详情新增概览/文件与图片/采集设置/统计标签；旧版页面保留并新增“新版控制台”入口
- 采集落库防护：群详情页显示「本地最新话题时间」；每次话题采集完成后对比采集前后最新话题时间，未推进时写入任务日志、任务结果与任务列表警告
- 话题打印 PDF：群详情页支持打印选中话题、最新前 N 个话题或全部话题；保留当前搜索词与标签筛选；大范围导出自动转后台任务并在完成后下载，避免请求超时；新增 `reportlab` 依赖并纳入打包
- 系统设置弹窗：集中编辑 Cookie、群组 ID、下载目录、数据库路径、爬虫运行参数，并显示开机自启与打开数据库目录入口；配置保存改为字段级合并，避免覆盖未展示配置
- 开机自动启动：原生菜单 `File → Auto Start at Login` 勾选开关（Windows/macOS），同时提供 IPC 接口
- 停止当日某时段定时采集：设置弹窗新增「停止本时段（当日）」按钮，跳过状态跨重启保留、次日自动恢复
- 桌面应用化改造（Electron + PyInstaller）
- 新增 Windows 绿色免安装版（portable target）
- 新增 `packaged_path.py` 打包路径适配模块，支持 `ZSXQ_DATA_DIR` 数据目录
- 新增 Electron 主进程 (`electron/main.js`) 与本地静态文件服务
- 新增 `DESKTOP_APP.md` 桌面应用用户文档
- 新增软件架构设计文档和需求规格说明书（现已合并进 `docs/开发指南.md`）
- 新增 `scripts/export_output_package.py`，可将现有 `output/` 打包为带 `manifest.json` 的可导入 ZIP
- 补充导出/导入包格式、manifest 字段、手工打包和冲突处理文档
- **定时采集 + 下载**：新增 `backend/schedule_manager.py` 常驻调度器，可在每天的多个时间段内按随机分钟间隔自动采集并下载；支持跨午夜时间段、随机间隔最小/最大值、按星球选择、采集/下载动作勾选，配置独立存放于数据目录 `schedule.toml`
  - 首页与群详情页新增「定时采集」入口（设置弹窗）
  - 新增 `/api/settings/schedule`（读写配置）与 `/api/schedule/run-now`（立即执行一次）
  - 任务面板登记 `scheduled_cycle` 任务类型，可查看实时日志
  - 定时启用状态与采集统计跨重启保留：重启后自动进入「进行中」，无需再次手动启用
  - 新增「保留采集日志」开关：开启后每次采集在弹窗打印一条日志（时间、时段、结果、明细），并展示今日/累计采集次数，次数与日志逐条对应
  - 采集日志独立持久化到数据目录 `schedule_runs.json`，最多保留最近一周（且不超过 100 条），一周外记录启动时及运行中自动清理
- **图片入库数据库**：图片二进制可直接保存进各群 SQLite（话题库/文件库/专栏库），图片列表查询不读 BLOB，不影响性能
  - 大于 3MB 的图片优先做 WebP q90 视觉无损压缩（实测 5.7MB → 0.5MB）；3MB 及以下原样入库（避免小图转码反而变大）；动图与原样超限图片保留原文件并打标记
  - 前端图片优先读数据库 BLOB，失败自动回退本地缓存代理；采集完成后自动触发入库，访问过的图片顺带回填
  - 群详情页新增「图片入库」入口，展示三库入库统计并支持手动补入库；新增 `pillow` 依赖，打包已收集 PIL 二进制
- 导出支持「单一导出（可多选星球）」与「全量导出」两种模式，均改为后台任务 + 进度轮询 + 完成后自动下载
- 导入支持「跳过 / 覆盖 / 合并」三种冲突策略，并生成逐群组的导入报告（保留最近 50 次）
- 导入报告弹窗重构：列表/详情分区，详情以表格结构化展示逐群结果、备份路径与错误明细

### 变更
- 前端改为 Next.js 静态导出模式
- API 客户端支持打包模式动态获取后端端口（每次请求动态解析，避免旧端口竞态）
- 后端路径管理、日志路径、数据库路径适配打包环境
- **安装版数据目录改为 exe 所在安装目录**（与绿色版一致），不再使用 `%APPDATA%\zsxq-crawler-desktop`；安装目录不可写时自动回退到 userData
  > 后续已调整：当前实现（`electron/main.js` 的 `getDataDir()`）为绿色版用
  > `PORTABLE_EXECUTABLE_DIR`、安装版用 Electron `userData`，避免向安装目录
  > （可能位于 `Program Files`）写用户数据。以代码为准。
- 安装版升级时自动将旧 userData 数据复制到新目录（保留旧目录作为备份）
- 新增英文原生菜单栏（File / Edit / View / Window / Help），`File → Open Local Database Folder`（`Ctrl+Shift+D`）可用系统文件管理器打开本地数据库目录
- 新增系统托盘支持：点击窗口最小化按钮后窗口隐藏到右下角托盘、任务栏不显示图标；单击托盘图标或右键菜单 `Show Window` 恢复窗口（并恢复任务栏图标），`Quit` 退出应用
- 导入改为 Electron 原生文件对话框（`select-import-file` IPC）+ 后端按本地路径读取（`/api/import/preview-path`、`/api/import/confirm-path`），避免 1GB+ 数据包经 HTTP 上传卡顿；网页环境保留上传方式作为回退
- 导出压缩统一使用内置 `zipfile.ZIP_DEFLATED`，manifest 增加 `compression` 标识，不依赖外部压缩软件
- 专栏设置项「缓存图片」更名为「下载图片」，后端兼容旧字段 `cacheImages`
- 统一导入/导出图标语义：导入向下箭头、导出向上箭头
- 修复 Windows 安装器未明确阻止在应用/后端仍运行时安装的问题：新增 NSIS 自定义检测，发现 `知识星球数据采集器.exe` 或 `zsxq-backend.exe` 仍运行时弹窗提示并中止安装
- 修复定时启用状态重启后需手动重新启用、运行状态在首个调度周期前显示「已停止」的问题
- 修复定时任务状态接口返回采集日志时因深拷贝退化为普通字典导致的 500 错误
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

### 变更
- 文档精简合并：`docs/` 由 14 份收敛为 6 份，删除同一批「初稿」骨架中的重复内容。`docs/软件架构设计文档.md`、`docs/软件需求规格说明书.md`、`docs/扩展指南.md` 的有效内容并入 `docs/开发指南.md`（架构分层、数据模型、目录布局、接口分类、扩展做法）；`docs/商业版UI重构与授权预留方案.md`、`docs/商业版品牌设计规范.md`、`docs/商业版高保真视觉稿规范.md`、`docs/闭源商业分发边界说明.md`、`docs/依赖授权审计清单.md`、`docs/开源许可证合规审查报告.md` 合并为 `docs/商业与合规.md`。`docs/维护手册.md` 与 `docs/使用手册.md` 保留并补齐导航，`CONTRIBUTING.md` 的过时命令与文档指引同步更新。同时按代码实况校正：安装版数据目录为 Electron `userData`（非安装目录）、导入报告位于 `output/logs/imports/`、版本与环境变量清单、`GET/POST /api/settings/{crawl,crawler,downloader}` 路由、技术栈实际版本（Electron 45.5.0 / Next.js 16.4.6 / Tailwind v4）。法务文件 `docs/THIRD_PARTY_NOTICES.md`、`docs/COMMERCIAL_LICENSE.md` 保持独立、不改名（由 `extraResources` 随包分发），并为新增的 `python-docx` 补上许可声明
- 构建残留清理：删除 `dist/output`（含导入时自动生成的 6 GB `import_backups` 快照）、`dist/win-unpacked`、`dist/cache`、`dist` 下的 `P_*.txt` / `ZSXQ_PROBE*.txt` 探针文件、`cache/images`、`build/` 与各缓存目录，释放约 7.9 GB；保留安装包与绿色版 exe

---

## [1.0.1] - 2026-12-15

### 变更
- **出厂默认采集节奏调慢**：请求间隔 `2–5 秒 → 5–10 秒`、长休眠 `180–300 秒 → 300–600 秒`、每批页数 `15 → 10`。改动点四处：`backend/crawl_pacing.py` 的 `CRAWL_SETTING_DEFAULTS`（服务端唯一出处）、`backend/columns_routes.py` 专栏采集的未传参兜底（2.0/5.0 → 5.0/10.0）、`frontend/src/components/CollectionPacingCards.tsx` 的初值、`docs/使用手册.md` 与 `frontend/src/lib/manual-content.ts` 的参数表。理由是这三项一直有一份更保守的「实战稳定档」，把它设为默认可直接降低 1059 概率；代价是请求密度降到约 1/2.8（实测图片入库约 0.3 张/秒 → 约 0.15 张/秒，8000 张图从约 7 小时变为约 15 小时）
- **版本号改为单一真值**：新增 `backend/version.py`，`backend/main.py` 的 FastAPI 元数据与 `GET /` 响应的 `version` 字段改为从它取（原先两处硬编码 `1.0.0`，升版后接口会与安装包不一致）；`scripts/static_check.py` 的「版本一致性」检查从「package.json + CHANGELOG + docs」扩展为**四处对齐**，新增 `backend/version.py` 校验
- **节奏默认值收敛为单一真值 + 新增门禁**：前端占位值集中到 `frontend/src/lib/crawl-defaults.ts`（两处组件不再各写一份数字，`CrawlSettingsDialog` 的「输入框清空后保存」兜底也改引用它）；`GET /api/settings/crawler` 在爬虫未初始化时原本另写了一份 `2.0/5.0/15`，改为读 `CRAWL_SETTING_DEFAULTS`；`scripts/static_check.py` 新增 `defaults` 检查，把后端常量与前端占位值、`docs/使用手册.md`、`docs/维护手册.md` §4、`manual-content.ts` 的参数表逐项比对（本次 14 处一致，故意改回旧值时能立刻 FAIL 并指出文件与正确值）。**改默认值从此只需改后端常量与 `crawl-defaults.ts`，文档漏改会被门禁拦下**
- **其余可调参数一并做成联动（`defaults` 检查扩到 81 处）**：范围从「采集节奏」扩到三组真值——① 采集/下载节奏的默认值与允许范围（`CRAWL_SETTING_DEFAULTS` / `CRAWL_SETTING_LIMITS` ↔ `CRAWL_DEFAULTS` / `CRAWL_LIMITS`）；② `[runtime]` 段 14 项后台刷新参数（`RUNTIME_SETTING_DEFAULTS` / `RUNTIME_SETTING_LIMITS` ↔ `api.ts` 同名常量）；③ 定时采集的范围与默认次数（`schedule_routes.py` 的 `Field(ge=, le=, default=)` ↔ 新增 `frontend/src/lib/schedule-defaults.ts` ↔ `SchedulePanel` 的 `DEFAULT_SETTINGS`）。同时修掉三处真实隐患：**下载面板的长休眠初值/兜底写的是 30–60 与 60–120 秒**，而它与采集共用 `long_sleep_interval_*`（300–600），用户清空输入框再保存会把采集节奏改快 5 倍；**「快速」档预设长休眠 30 秒低于后端下限 60 秒**，点保存后后端静默回退、界面却提示成功，现收敛到 `DOWNLOAD_PRESETS` 并校验每档合法；**`[runtime]` 面板数字没有 min/max 与夹取**，越界值同样被后端静默回退，现按 `RUNTIME_SETTING_LIMITS` 设范围并在保存前夹住、提示被修正的字段。调试页的延迟输入也改为引用同一套范围，并明确标注「批量采集会按采集中心设置覆盖」

### 升级说明
- **默认值只影响未写入 `config.toml` 的场景**（新装、重置设置）。已有 `[crawl]` 段的老用户升级后仍按自己保存的值运行——本机当前存的是 `5.0/10.0/300.0/600.0/10`，与新默认一致，无需操作。若某台机器存的是旧默认 `2.0/5.0/180.0/300.0/15`，升级后仍是旧值，需要手动在「采集中心 → 采集设置」调慢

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
- [x] 系统托盘支持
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
