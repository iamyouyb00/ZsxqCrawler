# -*- coding: utf-8 -*-
"""各模块测试脚本：按业务模块分组执行后端测试，并给出可读汇总。

与 `scripts/static_check.py` 的区别：
- `static_check.py` 只做静态检查（语法/类型/规则/文档），不跑 pytest；
- 本脚本跑**真实用例**，按模块分组，可单独执行某一组。

用法：

    python scripts/run_module_tests.py                 # 全部模块（等价 pytest tests -q）
    python scripts/run_module_tests.py --list          # 列出模块与对应测试文件
    python scripts/run_module_tests.py -m image        # 只跑图片入库模块
    python scripts/run_module_tests.py -m image,pacing # 跑多个模块
    python scripts/run_module_tests.py -v              # 透传 pytest 详细输出
    python scripts/run_module_tests.py --fail-fast     # 首个失败即停

退出码：0 全部通过；1 有失败；2 用法错误（未知模块名）。

模块划分依据业务边界（与 docs/软件大纲.md 第 3、4 节一致），
新增测试文件时请在 MODULES 中归入合适的模块，否则默认落在 "other"。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# 模块 -> 测试文件（相对 tests/backend/）。顺序与「先核心链路、后外围」一致。
MODULES: dict[str, dict] = {
    "image": {
        "label": "图片入库（回调/游标/预检/兜底）",
        "files": [
            "test_image_pending_order.py",
            "test_image_pending_index.py",
            "test_image_refresh_errors.py",
            "test_image_refresh_transient.py",
            "test_image_url_fallback.py",
            "test_image_backfill_progress.py",
            "test_image_backfill_cookie_precheck.py",
            "test_image_failure_counting.py",
            "test_image_transient_failure.py",
            "test_image_save_policy.py",
            "test_image_skip_mark_persistence.py",
            "test_image_proxy_pool.py",
            "test_topic_import_atomicity.py",
            "test_rate_limit_and_partial_failure.py",
            "test_outbound_queue_and_favorites.py",
            "test_diag_rate_limit.py",
        ],
        "hint": "失败时先看第 4 节专项验证：pending 口径、游标、Cookie 预检",
    },
    "crawl": {
        "label": "采集与节奏（含精华主题）",
        "files": [
            "test_crawl_pacing.py",
            "test_topic_light_sync.py",
            "test_persistence_closed_loop.py",
            "test_digest_and_must_read_columns.py",
            "test_columns_video_policy.py",
            "test_topic_search_fts.py",
        ],
        "hint": "精华走 scope=digests，必看是本机标记；全文检索看 test_topic_search_fts.py",
    },
    "download": {
        "label": "文件下载与文件名安全",
        "files": [
            "test_task_params_and_download_fixes.py",
            "test_download_filename_safety.py",
            "test_file_download_filters.py",
            "test_mobile_download_profile.py",
            "test_network_path_hardening.py",
        ],
        "hint": "统计口径应满足 completed+failed+skipped == total",
    },
    "account": {
        "label": "账号与群组发现（含凭据加密）",
        "files": [
            "test_account_group_detect.py",
            "test_groups_fetch_cache.py",
            "test_group_list_cache.py",
            "test_local_first_groups.py",
            "test_secret_store.py",
            "test_cookie_fallback_and_sync.py",
        ],
        "hint": "先确认 Cookie 是否失效（401），再怀疑缓存；凭据落盘必须是密文；config.toml 的 Cookie 坏了要自动用账号库修好",
    },
    "overview": {
        "label": "概览页轮询（revision 指纹）",
        "files": ["test_overview_revision.py"],
        "hint": "只有任务终态/导入/删除/重置才 +1；running 推进修订号等于没做优化",
    },
    "runtime": {
        "label": "后台刷新参数与出网闸门",
        "files": ["test_runtime_settings.py"],
        "hint": "默认值必须等于历史常量 60/30/300/30；闸门等待超时必须降级放行而不是报错",
    },
    "license": {
        "label": "授权与激活码",
        "files": ["test_license_signature.py"],
        "hint": "激活码必须验签通过；任意字符串能激活就是回归",
    },
    "schedule": {
        "label": "定时采集与配置回填",
        "files": ["test_schedule_catch_up.py", "test_schedule_config_backfill.py"],
        "hint": "检查 schedule.toml 是否被回写成完整配置",
    },
    "export": {
        "label": "导入导出",
        "files": ["test_docx_export.py", "test_import_merge.py", "test_topic_csv_export.py"],
        "hint": "Markdown/PDF 行为不变是回归红线；表格导出看 test_topic_csv_export.py",
    },
    "stats": {
        "label": "群统计与活跃度",
        "files": ["test_group_activity.py"],
        "hint": "活跃度看板全部来自本地库，不产生平台请求；窗口/月份/时段口径见用例",
    },
    "storage": {
        "label": "数据一致性与存储",
        "files": [
            "test_sqlite_wal.py",
            "test_topic_import_lock_retry.py",
            "test_store_batch_lock_retry.py",
            "test_readonly_page_connections.py",
            "test_favorites_sync_guard.py",
            "test_favorites_sync_rate_limit.py",
            "test_snowflake_id_serialization.py",
            "test_favorites_union.py",
            "test_security_hardening.py",
        ],
        "hint": "群锁/幂等/唯一索引问题在这组",
    },
    "ops": {
        "label": "任务日志、参数与环境",
        "files": ["test_task_log_window.py", "test_env_isolation.py"],
        "hint": "日志窗口裁剪与 venv 隔离",
    },
}


def _discover_all() -> set[str]:
    return {path.name for path in (ROOT / "tests" / "backend").glob("test_*.py")}


def _other_files() -> list[str]:
    known = {name for cfg in MODULES.values() for name in cfg["files"]}
    return sorted(_discover_all() - known)


def _resolve(modules: list[str]) -> list[str]:
    """把模块名展开成测试文件路径；未知模块名直接报错。"""
    unknown = [name for name in modules if name not in MODULES]
    if unknown:
        raise SystemExit(
            f"未知模块: {', '.join(unknown)}\n可用模块: {', '.join(sorted(MODULES))}"
        )
    tests_dir = ROOT / "tests" / "backend"
    paths: list[str] = []
    for name in modules:
        for filename in MODULES[name]["files"]:
            path = tests_dir / filename
            if not path.is_file():
                print(f"[WARN] 模块 {name} 声明的 {filename} 不存在（已跳过）")
                continue
            paths.append(str(path))
    return paths


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="按业务模块分组执行后端测试")
    parser.add_argument("-m", "--module", default="all", help="模块名，逗号分隔；all 表示全部")
    parser.add_argument("-v", "--verbose", action="store_true", help="透传 pytest -v")
    parser.add_argument("--fail-fast", action="store_true", help="首个失败即停")
    parser.add_argument("--list", action="store_true", help="列出模块与测试文件")
    parser.add_argument("--cov", action="store_true", help="附带覆盖率报告")
    args = parser.parse_args(argv)

    if args.list:
        print("模块清单（右侧为对应测试文件）：")
        for name, cfg in MODULES.items():
            print(f"\n  {name:10s} {cfg['label']}")
            for filename in cfg["files"]:
                mark = "" if (ROOT / "tests" / "backend" / filename).is_file() else "  [缺失]"
                print(f"             - {filename}{mark}")
            print(f"             提示: {cfg['hint']}")
        other = _other_files()
        if other:
            print("\n  未归类文件：")
            for filename in other:
                print(f"             - {filename}")
        return 0

    if args.module.strip().lower() == "all":
        modules = list(MODULES)
    else:
        modules = [part.strip() for part in args.module.split(",") if part.strip()]

    paths = _resolve(modules)
    if not paths:
        print("没有可执行的测试文件。")
        return 2

    print("执行模块：")
    for name in modules:
        print(f"  - {name}: {MODULES[name]['label']}")
    print(f"测试文件 {len(paths)} 个\n")

    cmd = [PY, "-m", "pytest", *paths, "-q"]
    if args.verbose:
        cmd.append("-v")
    if args.fail_fast:
        cmd.append("-x")
    if args.cov:
        cmd += ["--cov=backend", "--cov-report=term-missing"]

    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        print("\n[FAIL] 有测试失败。按模块排查提示：")
        for name in modules:
            print(f"  {name}: {MODULES[name]['hint']}")
        return 1
    print("\n[PASS] 所选模块全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
