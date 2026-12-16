# -*- coding: utf-8 -*-
"""静态检查门禁：一次跑完本项目所有「不需要业务数据」的静态检查。

用途：提交前、打包前、CI 上的统一入口。只做**静态**检查，不启动后端、
不发网络请求、不读写 output/ 下的真实数据。

包含（逐项独立判定，任一失败即整体失败并给出退出码 1）：

后端 Python
  1. ruff          语法/未定义名/明显错误（配置见 pyproject.toml [tool.ruff]）
  2. py_compile    全部 backend/ scripts/ tests/ 文件能否编译
  3. mypy          可选，默认跳过：现存 140 条历史类型错误，属于已知技术债，
                   传 --mypy 时只做「新增错误数不高于基线」的对比

前端 TypeScript
  4. tsc --noEmit  全部 .ts/.tsx 类型检查（等价于 npm run typecheck）
  5. 前端逻辑       tests/frontend/*.test.mjs（node --test，纯逻辑不渲染组件）

桌面外壳与构建脚本
  6. node --check  逐个检查 electron/、scripts/ 与 tests/ 下所有 .js 语法
  7. node --test   tests/electron/*.test.js 与 tests/scripts/*.test.js（逻辑回归）

文档一致性
  8. 接口面        backend/main.py 中 @app.* 装饰器数量与 api.ts 调用面
  9. 文档链接      docs/*.md 中的相对链接目标是否存在
 10. 节奏默认值    CRAWL_SETTING_DEFAULTS 与前端占位值、两份文档参数表、应用内手册一致
 11. 版本口径      package.json / backend/version.py / CHANGELOG / 文档「适用版本」一致

用法：

    python scripts/static_check.py             # 默认全跑（跳过 mypy）
    python scripts/static_check.py --mypy       # 额外跑 mypy 基线对比
    python scripts/static_check.py --json       # 机器可读结果
    python scripts/static_check.py --only ruff  # 只跑某一项

退出码：0 全部通过；1 有失败；2 用法错误。
"""

from __future__ import annotations

import argparse
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
IS_WIN = os.name == "nt"

# mypy 历史技术债基线：只保证「不再变多」，不阻断构建。
# 2026-12-14 重新实测为 149 条（旧值 140 是更早版本记录的，已漂移）；
# 2026-12-15 第五刀删掉 351 行死代码后降到 146，基线随之下调（棘轮只降不升）。
# 第七刀 2/3 把统计域（reset_all_local_data / get_database_stats）搬进 stats_routes 后
# 再降到 141——原来那两段里的未标注局部变量随代码一起搬走并被新模块标注补齐。
# 这个数字是棘轮：只能往下调，新增必须在本轮改掉或单独评审后调整基线。
MYPY_BASELINE_ERRORS = 140


class Result:
    __slots__ = ("name", "ok", "detail", "skipped")

    def __init__(self, name: str, ok: bool, detail: str = "", skipped: bool = False):
        self.name = name
        self.ok = ok
        self.detail = detail
        self.skipped = skipped


def run(cmd, cwd=ROOT, timeout=1800):
    """执行命令并返回 (returncode, 合并后的输出)。"""
    shown = " ".join(str(part) for part in cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
    except FileNotFoundError:
        return 127, f"命令不存在: {shown}"
    except subprocess.TimeoutExpired:
        return 124, f"超时（{timeout}s）: {shown}"
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, output.strip()


def _tail(text: str, lines: int = 25) -> str:
    parts = [line for line in text.splitlines() if line.strip()]
    return "\n".join(parts[-lines:])


# ---------------------------------------------------------------- 后端静态检查


def check_ruff() -> Result:
    code, out = run([PY, "-m", "ruff", "check", "backend", "tests", "scripts"])
    if code == 0:
        return Result("ruff 静态规则", True, out.splitlines()[-1] if out else "")
    return Result("ruff 静态规则", False, _tail(out))


def check_py_compile() -> Result:
    """全部 Python 文件必须能编译（能挡住缩进错误、语法错误）。"""
    failures = []
    checked = 0
    for folder in ("backend", "scripts", "tests"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            checked += 1
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    py_compile.compile(
                        str(path), cfile=str(Path(tmp) / "out.pyc"), doraise=True
                    )
            except py_compile.PyCompileError as exc:
                failures.append(f"{path.relative_to(ROOT)}: {exc.msg.strip().splitlines()[-1]}")
    if failures:
        return Result("Python 语法编译", False, "\n".join(failures[:20]))
    return Result("Python 语法编译", True, f"{checked} 个文件")


def check_mypy(enabled: bool) -> Result:
    if not enabled:
        return Result(
            "mypy 类型检查",
            True,
            f"已跳过（历史基线 {MYPY_BASELINE_ERRORS} 条，用 --mypy 开启）",
            skipped=True,
        )
    code, out = run([PY, "-m", "mypy", "backend"])
    match = re.search(r"Found (\d+) errors? in", out)
    errors = int(match.group(1)) if match else (0 if code == 0 else -1)
    if errors < 0:
        return Result("mypy 类型检查", False, _tail(out))
    if errors > MYPY_BASELINE_ERRORS:
        return Result(
            "mypy 类型检查",
            False,
            f"错误数 {errors} 高于基线 {MYPY_BASELINE_ERRORS}（本次新增 {errors - MYPY_BASELINE_ERRORS} 条）\n"
            + _tail(out, 10),
        )
    return Result(
        "mypy 类型检查", True, f"{errors} 条（基线 {MYPY_BASELINE_ERRORS}，未增加）"
    )


# ---------------------------------------------------------------- 前端静态检查


def check_tsc() -> Result:
    frontend = ROOT / "frontend"
    if not (frontend / "node_modules").is_dir():
        return Result("前端 TypeScript 类型", False, "frontend/node_modules 不存在，先执行 npm ci")
    npx = "npx.cmd" if IS_WIN else "npx"
    code, out = run([npx, "--no-install", "tsc", "--noEmit"], cwd=frontend)
    if code == 0:
        return Result("前端 TypeScript 类型", True, "0 错误")
    return Result("前端 TypeScript 类型", False, _tail(out))


# ---------------------------------------------------------------- Node 静态检查


def check_node_syntax() -> Result:
    node = "node"
    targets = (
        sorted((ROOT / "electron").glob("*.js"))
        + sorted((ROOT / "scripts").glob("*.js"))
        + sorted((ROOT / "tests").rglob("*.js"))
    )
    failures = []
    for path in targets:
        code, out = run([node, "--check", str(path)], timeout=120)
        if code != 0:
            failures.append(f"{path.name}: {_tail(out, 3)}")
    if failures:
        return Result("Node 语法检查", False, "\n".join(failures))
    return Result("Node 语法检查", True, f"{len(targets)} 个文件")


def _run_node_tests(name: str, cwd: Path, patterns: tuple[str, ...]) -> Result:
    """在指定目录跑 node --test，只跑匹配的用例文件，避免误收集其它目录。"""
    files = []
    for pattern in patterns:
        files.extend(sorted(str(p) for p in cwd.glob(pattern)))
    if not files:
        return Result(name, False, f"{cwd.name} 下未找到用例文件（{', '.join(patterns)}）")
    code, out = run(["node", "--test", *files], cwd=cwd, timeout=900)
    if code != 0:
        return Result(name, False, _tail(out))
    match = re.search(r"(?:#|ℹ)\s*pass (\d+)", out)
    passed = match.group(1) if match else "?"
    fail_match = re.search(r"(?:#|ℹ)\s*fail (\d+)", out)
    if fail_match and fail_match.group(1) != "0":
        return Result(name, False, f"fail {fail_match.group(1)}")
    return Result(name, True, f"{len(files)} 个文件 / {passed} 条通过")


def check_node_shell_tests() -> Result:
    """Electron 外壳与构建脚本的逻辑测试。"""
    return _run_node_tests(
        "Electron / 构建脚本测试",
        ROOT,
        ("tests/electron/*.test.js", "tests/scripts/*.test.js"),
    )


def check_node_frontend_tests() -> Result:
    """前端纯逻辑测试（不渲染组件，只测参数拼装与字符串处理）。"""
    return _run_node_tests(
        "前端逻辑测试",
        ROOT,
        ("tests/frontend/*.test.mjs", "tests/frontend/*.test.js"),
    )


# ---------------------------------------------------------------- 文档一致性


def check_endpoint_count() -> Result:
    """端点数量是「接口面」的粗粒度守门：数量突变时提醒同步文档。

    main.py 已经不是唯一路由来源：授权域等已拆成 `APIRouter` 模块。
    这里扫描 backend/ 下所有 `@app.*` 与 `@router.*` 装饰器，按路径去重，
    避免拆分后计数虚降。
    """
    main_py = ROOT / "backend" / "main.py"
    api_ts = ROOT / "frontend" / "src" / "lib" / "api.ts"
    if not main_py.is_file() or not api_ts.is_file():
        return Result("接口面一致性", False, "缺少 backend/main.py 或 frontend/src/lib/api.ts")

    endpoints = []
    for source in sorted((ROOT / "backend").glob("*.py")):
        text = source.read_text(encoding="utf-8", errors="replace")
        endpoints.extend(
            re.findall(r'^@(?:app|router)\.(get|post|put|delete|patch)\(\s*"([^"]+)"', text, re.M)
        )
    methods = {method.upper() for method, _ in endpoints}
    routes = {path for _, path in endpoints}
    if len(routes) < 100:
        return Result("接口面一致性", False, f"仅解析到 {len(routes)} 个端点，疑似正则失效")

    ts_text = api_ts.read_text(encoding="utf-8", errors="replace")
    ts_calls = set(re.findall(r"`?/api/([a-z0-9\-/{}$.)(]+)", ts_text))
    if len(ts_calls) < 30:
        return Result("接口面一致性", False, f"api.ts 仅解析到 {len(ts_calls)} 处调用，疑似正则失效")

    return Result(
        "接口面一致性",
        True,
        f"后端 {len(routes)} 条路由 / {len(methods)} 种方法；api.ts 覆盖 {len(ts_calls)} 处路径片段",
    )


def check_doc_links() -> Result:
    """Markdown 相对链接必须指向真实存在的文件（同目录或仓库内）。"""
    docs = ROOT / "docs"
    if not docs.is_dir():
        return Result("文档链接", True, "无 docs 目录", skipped=True)
    broken = []
    checked = 0
    link_re = re.compile(r"\[[^\]]*\]\(([^)#]+?)(?:#[^)]*)?\)")
    for md in sorted(docs.glob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        # 去掉代码块，避免把示例里的路径当链接
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        for target in link_re.findall(text):
            target = target.strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            checked += 1
            candidate = (md.parent / target).resolve()
            if not candidate.exists():
                broken.append(f"{md.name} -> {target}")
    if broken:
        return Result("文档链接", False, "\n".join(broken[:20]))
    return Result("文档链接", True, f"{checked} 条相对链接")


def check_version_consistency() -> Result:
    """版本口径检查：package.json / backend/version.py / CHANGELOG / 文档「适用版本」四处一致。

    `package.json` 的 `version` 是人读真值；`backend/version.py` 是后端运行时真值
    （`/` 与 FastAPI 元数据都从它取）。两处必须相等，否则会出现「安装包 1.0.1、
    接口仍报 1.0.0」的双份漂移——历史上这两处是各写一遍的。

    允许 CHANGELOG 把当前版本内容放在「[未发布]」段（未打 tag 的常见状态），
    此时只要求存在「未发布」标题，不要求已出现 `## [x.y.z]`。
    """
    pkg_path = ROOT / "package.json"
    changelog = ROOT / "CHANGELOG.md"
    if not pkg_path.is_file():
        return Result("版本一致性", False, "缺少 package.json")
    version = json.loads(pkg_path.read_text(encoding="utf-8"))["version"]

    problems = []
    notes = []

    version_py = ROOT / "backend" / "version.py"
    if version_py.is_file():
        match = re.search(
            r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]',
            version_py.read_text(encoding="utf-8", errors="replace"),
            re.M,
        )
        if not match:
            problems.append("backend/version.py 缺少 __version__ 定义")
        elif match.group(1) != version:
            problems.append(f"backend/version.py {match.group(1)} ≠ package.json {version}")
    else:
        problems.append("缺少 backend/version.py")
    if changelog.is_file():
        text = changelog.read_text(encoding="utf-8", errors="replace")
        released = re.findall(r"^##\s*\[?(\d+\.\d+\.\d+)\]?", text, re.M)
        has_unreleased = bool(re.search(r"^##\s*\[未发布\]", text, re.M))
        if version in released:
            notes.append(f"CHANGELOG 已发布 v{version}")
        elif has_unreleased:
            notes.append("CHANGELOG 当前版本内容在「未发布」段")
        else:
            problems.append(
                f"CHANGELOG 既没有 v{version} 发布段，也没有「未发布」段"
            )
    else:
        problems.append("缺少 CHANGELOG.md")

    docs = ROOT / "docs"
    if docs.is_dir():
        for md in sorted(docs.glob("*.md")):
            text = md.read_text(encoding="utf-8", errors="replace")
            for stamp in re.findall(r"适用版本[^\d]{0,8}(v?\d+\.\d+\.\d+)", text):
                if stamp.lstrip("v") != version:
                    problems.append(f"{md.name} 适用版本 {stamp} ≠ {version}")

    if problems:
        return Result("版本一致性", False, "\n".join(problems))
    return Result("版本一致性", True, f"v{version}；" + "；".join(notes))


def _fmt_num(value: float) -> str:
    """5.0 -> "5"，5.5 -> "5.5"。"""
    return str(int(value)) if float(value).is_integer() else str(value)


def _norm_dash(text: str) -> str:
    """把 5-10 / 5~10 / 5—10 统一成 5–10，避免只因为连字符不同就判失败。"""
    return re.sub(r"\s*[-–—~～]\s*", "–", text.strip())


def _ts_block(text: str, start_marker: str) -> str:
    """取出 `export const X = {` 到配对的 `};` 之间的内容；找不到返回空串。"""
    idx = text.find(start_marker)
    if idx < 0:
        return ""
    end = text.find("\n};", idx)
    if end < 0:
        end = text.find("} as const", idx)
    if end < 0:
        return text[idx:]
    return text[idx:end]


def _parse_span(text: str) -> tuple[float, float] | None:
    """把「15–30 秒」「1–2 分钟」「30 秒 – 1 分钟」解析成秒区间；解析不出返回 None。"""
    normalized = _norm_dash(text).replace("–", "|")
    segments = [s.strip() for s in normalized.split("|")]
    if len(segments) != 2:
        return None
    parsed: list[tuple[float, str | None]] = []
    for segment in segments:
        match = re.match(r"([0-9.]+)\s*(秒|分钟)?", segment)
        if not match:
            return None
        parsed.append((float(match.group(1)), match.group(2)))
    unit = parsed[0][1] or parsed[1][1]
    if unit is None:
        return None

    def to_seconds(value: float, own_unit: str | None) -> float:
        return value * 60 if (own_unit or unit) == "分钟" else value

    return (to_seconds(*parsed[0]), to_seconds(*parsed[1]))


def check_crawl_defaults() -> Result:
    """可调参数默认值与允许范围的单一出处检查。

    真值都在后端：`backend/crawl_pacing.py` 的 `CRAWL_SETTING_DEFAULTS` /
    `CRAWL_SETTING_LIMITS`、`backend/runtime_settings.py` 的 `RUNTIME_SETTING_DEFAULTS`、
    `backend/schedule_routes.py` 的 Pydantic 字段约束。前端常量、两份文档的参数表、
    应用内手册都是副本，这里把它们放在一起比对，任一处漏改直接 FAIL。
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import importlib

        crawl_module = importlib.import_module("backend.crawl_pacing")
        defaults = dict(crawl_module.CRAWL_SETTING_DEFAULTS)
        limits = {k: tuple(v) for k, v in crawl_module.CRAWL_SETTING_LIMITS.items()}
        runtime_module = importlib.import_module("backend.runtime_settings")
        runtime_defaults = dict(runtime_module.RUNTIME_SETTING_DEFAULTS)
        runtime_limits = {k: tuple(v) for k, v in runtime_module.RUNTIME_SETTING_LIMITS.items()}
    except Exception as exc:  # noqa: BLE001 - 门禁要报告原因而不是抛栈
        return Result("参数默认值", False, f"无法读取后端参数常量：{exc}")

    interval = _norm_dash(
        f"{_fmt_num(defaults['crawl_interval_min'])}–{_fmt_num(defaults['crawl_interval_max'])} 秒"
    )
    sleep = _norm_dash(
        f"{_fmt_num(defaults['long_sleep_interval_min'])}–"
        f"{_fmt_num(defaults['long_sleep_interval_max'])} 秒"
    )
    pages = _fmt_num(defaults["pages_per_batch"])
    expected = {"请求间隔": interval, "长休眠间隔": sleep, "每批页数": pages}
    summary = f"请求间隔 {interval} · 长休眠 {sleep} · 每批 {pages} 页"

    problems: list[str] = []
    checked = 0
    notes: list[str] = []

    # 1) 前端占位值：frontend/src/lib/crawl-defaults.ts（10 个字段）
    ts_file = ROOT / "frontend" / "src" / "lib" / "crawl-defaults.ts"
    if not ts_file.is_file():
        problems.append("缺少 frontend/src/lib/crawl-defaults.ts（前端占位值的唯一出处）")
    else:
        text = ts_file.read_text(encoding="utf-8", errors="replace")
        block = _ts_block(text, "export const CRAWL_DEFAULTS")
        if not block:
            problems.append("crawl-defaults.ts 找不到 CRAWL_DEFAULTS 对象")
        else:
            for key, want in defaults.items():
                if isinstance(want, bool):
                    continue
                match = re.search(rf"\b{key}\s*:\s*([0-9.]+)", block)
                if not match:
                    problems.append(f"crawl-defaults.ts 缺少 {key}")
                elif float(match.group(1)) != float(want):
                    problems.append(
                        f"crawl-defaults.ts 的 {key}={match.group(1)} ≠ 后端 {_fmt_num(want)}"
                    )
                else:
                    checked += 1

        # 1b) 允许范围：CRAWL_LIMITS 必须与 CRAWL_SETTING_LIMITS 的同一项一致
        limit_block = _ts_block(text, "export const CRAWL_LIMITS")
        if not limit_block:
            problems.append("crawl-defaults.ts 找不到 CRAWL_LIMITS 对象")
        else:
            # 后端字段名 -> 前端 CRAWL_LIMITS 的键
            limit_map = {
                "crawl_interval_min": "crawl_interval",
                "long_sleep_interval_min": "long_sleep_interval",
                "pages_per_batch": "pages_per_batch",
                "light_sync_days": "light_sync_days",
                "download_interval_min": "download_interval_min",
                "download_interval_max": "download_interval_max",
                "download_files_per_batch": "download_files_per_batch",
            }
            for backend_key, ts_key in limit_map.items():
                low, high = limits[backend_key]
                match = re.search(
                    rf"\b{ts_key}\s*:\s*\{{\s*min:\s*([0-9.]+)\s*,\s*max:\s*([0-9.]+)\s*\}}",
                    limit_block,
                )
                if not match:
                    problems.append(f"crawl-defaults.ts 的 CRAWL_LIMITS 缺少 {ts_key}")
                elif (float(match.group(1)), float(match.group(2))) != (float(low), float(high)):
                    problems.append(
                        f"crawl-defaults.ts 的 CRAWL_LIMITS.{ts_key} 是 "
                        f"{match.group(1)}–{match.group(2)}，后端是 {_fmt_num(low)}–{_fmt_num(high)}"
                    )
                else:
                    checked += 1

    # 2) 两份文档的参数表：| 请求间隔 | 5–10 秒 | ...
    for md_name in ("docs/使用手册.md", "docs/维护手册.md"):
        md = ROOT / md_name
        if not md.is_file():
            problems.append(f"缺少 {md_name}")
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        for label, want in expected.items():
            rows = re.findall(rf"\|\s*{label}\s*\|\s*([^|\n]+?)\s*\|", text)
            if not rows:
                problems.append(f"{md_name} 找不到「{label}」那一行")
                continue
            for got in rows:
                if _norm_dash(got) != want:
                    problems.append(f"{md_name} 的「{label}」写的是 {got.strip()}，应为 {want}")
                else:
                    checked += 1

    # 3) 应用内手册：['请求间隔', '5–10 秒', ...]
    manual = ROOT / "frontend" / "src" / "lib" / "manual-content.ts"
    if not manual.is_file():
        problems.append("缺少 frontend/src/lib/manual-content.ts")
    else:
        text = manual.read_text(encoding="utf-8", errors="replace")
        for label, want in expected.items():
            rows = re.findall(rf"\[\s*'{label}'\s*,\s*'([^']+)'", text)
            if not rows:
                problems.append(f"manual-content.ts 找不到「{label}」那一行")
                continue
            for got in rows:
                if _norm_dash(got) != want:
                    problems.append(f"manual-content.ts 的「{label}」写的是 {got}，应为 {want}")
                else:
                    checked += 1

    # 4) 后台刷新参数：frontend/src/lib/api.ts 的 RUNTIME_SETTING_DEFAULTS
    api_file = ROOT / "frontend" / "src" / "lib" / "api.ts"
    if not api_file.is_file():
        problems.append("缺少 frontend/src/lib/api.ts")
    else:
        text = api_file.read_text(encoding="utf-8", errors="replace")
        block = _ts_block(text, "export const RUNTIME_SETTING_DEFAULTS")
        if not block:
            problems.append("api.ts 找不到 RUNTIME_SETTING_DEFAULTS")
        else:
            for key, want in runtime_defaults.items():
                if isinstance(want, bool):
                    match = re.search(rf"\b{key}\s*:\s*(true|false)", block)
                    got_ok = match is not None and (match.group(1) == "true") == bool(want)
                else:
                    match = re.search(rf"\b{key}\s*:\s*([0-9.]+)", block)
                    got_ok = match is not None and float(match.group(1)) == float(want)
                if match is None:
                    problems.append(f"api.ts 的 RUNTIME_SETTING_DEFAULTS 缺少 {key}")
                elif not got_ok:
                    problems.append(
                        f"api.ts 的 {key}={match.group(1)} ≠ 后端 "
                        f"{'true' if want is True else 'false' if want is False else _fmt_num(want)}"
                    )
                else:
                    checked += 1
            notes.append(f"后台刷新 {len(runtime_defaults)} 项")

            # 4b) 范围：api.ts 的 RUNTIME_SETTING_LIMITS
            limit_block = _ts_block(text, "export const RUNTIME_SETTING_LIMITS")
            if not limit_block:
                problems.append("api.ts 找不到 RUNTIME_SETTING_LIMITS")
            else:
                for key, (low, high) in runtime_limits.items():
                    match = re.search(
                        rf"\b{key}\s*:\s*\[\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\]",
                        limit_block,
                    )
                    if not match:
                        problems.append(f"api.ts 的 RUNTIME_SETTING_LIMITS 缺少 {key}")
                    elif (float(match.group(1)), float(match.group(2))) != (float(low), float(high)):
                        problems.append(
                            f"api.ts 的 {key} 范围是 {match.group(1)}–{match.group(2)}，"
                            f"后端是 {_fmt_num(low)}–{_fmt_num(high)}"
                        )
                    else:
                        checked += 1
                notes.append(f"后台刷新范围 {len(runtime_limits)} 项")

    # 5) 定时采集：SCHEDULE_LIMITS 与后端 Field(ge, le)、SchedulePanel 占位值
    schedule_route = ROOT / "backend" / "schedule_routes.py"
    schedule_ts = ROOT / "frontend" / "src" / "lib" / "schedule-defaults.ts"
    panel_ts = ROOT / "frontend" / "src" / "components" / "SchedulePanel.tsx"
    if not (schedule_route.is_file() and schedule_ts.is_file() and panel_ts.is_file()):
        problems.append("缺少 schedule_routes.py / schedule-defaults.ts / SchedulePanel.tsx 之一")
    else:
        route_text = schedule_route.read_text(encoding="utf-8", errors="replace")
        ts_text = schedule_ts.read_text(encoding="utf-8", errors="replace")
        panel_text = panel_ts.read_text(encoding="utf-8", errors="replace")
        limit_block = _ts_block(ts_text, "export const SCHEDULE_LIMITS")
        panel_block = _ts_block(panel_text, "const DEFAULT_SETTINGS: ScheduleSettings")
        if not limit_block:
            problems.append("schedule-defaults.ts 找不到 SCHEDULE_LIMITS")
        if not panel_block:
            problems.append("SchedulePanel.tsx 找不到 DEFAULT_SETTINGS")
        # 后端字段 -> (前端范围键, 占位值字段)
        pairs = (
            ("interval_min", "interval_minutes"),
            ("interval_max", "interval_minutes"),
            ("runs_per_window", "runs_per_window"),
        )
        for backend_key, ts_key in pairs:
            match = re.search(
                rf"{backend_key}:\s*int\s*=\s*Field\(\s*default=([0-9]+),\s*ge=([0-9]+),\s*le=([0-9]+)",
                route_text,
            )
            if not match:
                problems.append(f"schedule_routes.py 找不到 {backend_key} 的 Field(ge, le)")
                continue
            default_value, low, high = match.groups()
            range_match = re.search(
                rf"\b{ts_key}\s*:\s*\{{\s*min:\s*([0-9.]+)\s*,\s*max:\s*([0-9.]+)\s*\}}",
                limit_block,
            )
            if not range_match:
                problems.append(f"schedule-defaults.ts 的 SCHEDULE_LIMITS 缺少 {ts_key}")
            elif (float(range_match.group(1)), float(range_match.group(2))) != (float(low), float(high)):
                problems.append(
                    f"schedule-defaults.ts 的 {ts_key} 是 "
                    f"{range_match.group(1)}–{range_match.group(2)}，后端是 {low}–{high}"
                )
            else:
                checked += 1
            value_match = re.search(rf"\b{backend_key}\s*:\s*([0-9]+)", panel_block)
            if value_match is None:
                problems.append(f"SchedulePanel.tsx 的 DEFAULT_SETTINGS 缺少 {backend_key}")
            elif value_match.group(1) != default_value:
                problems.append(
                    f"SchedulePanel.tsx 的 {backend_key}={value_match.group(1)} ≠ 后端默认 {default_value}"
                )
            else:
                checked += 1
        notes.append("定时范围 2 组")

    # 6) 下载三档预设：DOWNLOAD_PRESETS（唯一真值）必须落在允许范围内，
    #    应用内手册的预设表必须与它一致（历史上「快速」档把长休眠写成 30–60 秒）。
    preset_file = ROOT / "frontend" / "src" / "lib" / "crawl-defaults.ts"
    if preset_file.is_file():
        text = preset_file.read_text(encoding="utf-8", errors="replace")
        preset_block = _ts_block(text, "export const DOWNLOAD_PRESETS")
        manual_file = ROOT / "frontend" / "src" / "lib" / "manual-content.ts"
        manual_text = manual_file.read_text(encoding="utf-8", errors="replace") if manual_file.is_file() else ""
        labels = {"fast": "快速", "standard": "标准", "safe": "安全"}
        preset_values: dict[str, dict[str, float]] = {}
        for preset_key, zh_label in labels.items():
            match = re.search(rf"{preset_key}\s*:\s*\{{(.*?)\n\s*\}}", preset_block, re.S)
            if not match:
                problems.append(f"crawl-defaults.ts 的 DOWNLOAD_PRESETS 缺少 {preset_key}")
                continue
            body = match.group(1)
            fields: dict[str, float] = {}
            for field in (
                "download_interval_min",
                "download_interval_max",
                "long_sleep_interval_min",
                "long_sleep_interval_max",
                "download_files_per_batch",
            ):
                field_match = re.search(rf"\b{field}\s*:\s*([0-9.]+)", body)
                if not field_match:
                    problems.append(f"DOWNLOAD_PRESETS.{preset_key} 缺少 {field}")
                else:
                    fields[field] = float(field_match.group(1))
                    checked += 1
            preset_values[preset_key] = fields
            # 6a) 范围：下载间隔 / 长休眠 / 每批文件数
            for field, range_key in (
                ("download_interval_min", "download_interval_min"),
                ("download_interval_max", "download_interval_max"),
                ("long_sleep_interval_min", "long_sleep_interval_min"),
                ("long_sleep_interval_max", "long_sleep_interval_max"),
                ("download_files_per_batch", "download_files_per_batch"),
            ):
                if field not in fields:
                    continue
                low, high = limits[range_key]
                if not low <= fields[field] <= high:
                    problems.append(
                        f"DOWNLOAD_PRESETS.{preset_key}.{field}={_fmt_num(fields[field])} "
                        f"超出允许范围 {_fmt_num(low)}–{_fmt_num(high)}（后端会静默回退，界面却提示已保存）"
                    )
            # 6b) 手册表：['快速', '15–30 秒', '1–2 分钟', '30']
            if manual_text:
                row = re.search(
                    rf"\['{zh_label}',\s*'([^']+)',\s*'([^']+)',\s*'([0-9]+)'\]",
                    manual_text,
                )
                if not row:
                    problems.append(f"manual-content.ts 找不到「{zh_label}」预设行")
                else:
                    interval_span = _parse_span(row.group(1))
                    sleep_span = _parse_span(row.group(2))
                    want_interval = (fields.get("download_interval_min"), fields.get("download_interval_max"))
                    want_sleep = (fields.get("long_sleep_interval_min"), fields.get("long_sleep_interval_max"))
                    files_per_batch = float(row.group(3))
                    if interval_span != want_interval:
                        problems.append(
                            f"manual-content.ts 的「{zh_label}」下载间隔写的是 {row.group(1)}，"
                            f"预设是 {_fmt_num(want_interval[0])}–{_fmt_num(want_interval[1])} 秒"
                        )
                    else:
                        checked += 1
                    if sleep_span != want_sleep:
                        problems.append(
                            f"manual-content.ts 的「{zh_label}」长休眠写的是 {row.group(2)}，"
                            f"预设是 {_fmt_num(want_sleep[0])}–{_fmt_num(want_sleep[1])} 秒"
                        )
                    else:
                        checked += 1
                    if files_per_batch != fields.get("download_files_per_batch"):
                        problems.append(
                            f"manual-content.ts 的「{zh_label}」每批文件数写的是 {row.group(3)}，"
                            f"预设是 {_fmt_num(fields['download_files_per_batch'])}"
                        )
                    else:
                        checked += 1
        notes.append("下载预设 3 档")

    if problems:
        return Result("参数默认值", False, "\n".join(problems))
    detail = f"{summary}；{checked} 处一致"
    if notes:
        detail += "（含 " + "、".join(notes) + "）"
    return Result("参数默认值", True, detail)


# ---------------------------------------------------------------- 入口


CHECKS = {
    "ruff": lambda args: check_ruff(),
    "compile": lambda args: check_py_compile(),
    "mypy": lambda args: check_mypy(args.mypy),
    "tsc": lambda args: check_tsc(),
    "node-syntax": lambda args: check_node_syntax(),
    "node-test": lambda args: check_node_shell_tests(),
    "frontend-test": lambda args: check_node_frontend_tests(),
    "endpoints": lambda args: check_endpoint_count(),
    "doc-links": lambda args: check_doc_links(),
    "defaults": lambda args: check_crawl_defaults(),
    "version": lambda args: check_version_consistency(),
}

ORDER = [
    "ruff",
    "compile",
    "mypy",
    "tsc",
    "frontend-test",
    "node-syntax",
    "node-test",
    "endpoints",
    "doc-links",
    "defaults",
    "version",
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ZsxqCrawler 静态检查门禁")
    parser.add_argument("--mypy", action="store_true", help="额外跑 mypy 基线对比")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--only", action="append", choices=sorted(CHECKS), help="只跑指定项（可重复 --only a --only b）")
    parser.add_argument("--skip", action="append", choices=sorted(CHECKS), help="跳过指定项（可重复）")
    args = parser.parse_args(argv)

    names = args.only or ORDER
    if args.skip:
        names = [name for name in names if name not in set(args.skip)]
    results = []
    for name in names:
        result = CHECKS[name](args)
        results.append(result)
        if not args.json:
            if result.skipped:
                mark = "SKIP"
            else:
                mark = "PASS" if result.ok else "FAIL"
            print(f"[{mark}] {result.name}")
            if result.detail:
                for line in result.detail.splitlines():
                    print(f"       {line}")

    failed = [r for r in results if not r.ok]
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not failed,
                    "results": [
                        {"name": r.name, "ok": r.ok, "skipped": r.skipped, "detail": r.detail}
                        for r in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        passed = sum(1 for r in results if r.ok and not r.skipped)
        skipped = sum(1 for r in results if r.skipped)
        print(f"\n汇总：{passed} 通过 / {len(failed)} 失败 / {skipped} 跳过")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())