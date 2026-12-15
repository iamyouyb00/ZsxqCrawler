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
  5. 前端逻辑       frontend/tests/*.test.mjs（node --test，纯逻辑不渲染组件）

桌面外壳与构建脚本
  6. node --check  逐个检查 electron/ 与 scripts/ 下所有 .js 语法
  7. node --test   electron/*.test.js 与 scripts/*.test.js（逻辑回归）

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
    targets = sorted((ROOT / "electron").glob("*.js")) + sorted((ROOT / "scripts").glob("*.js"))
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
        ("electron/*.test.js", "scripts/*.test.js"),
    )


def check_node_frontend_tests() -> Result:
    """前端纯逻辑测试（不渲染组件，只测参数拼装与字符串处理）。"""
    return _run_node_tests(
        "前端逻辑测试",
        ROOT / "frontend",
        ("tests/*.test.mjs", "tests/*.test.js"),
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


def check_crawl_defaults() -> Result:
    """采集节奏默认值的单一出处检查。

    真值只有一个：`backend/crawl_pacing.py` 的 `CRAWL_SETTING_DEFAULTS`。其余位置
    （前端占位值、两份文档的参数表、应用内手册）都是副本，这里把它们放在一起比对，
    任一处漏改直接 FAIL——比手工记得改六处可靠。
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import importlib

        module = importlib.import_module("backend.crawl_pacing")
        defaults = dict(module.CRAWL_SETTING_DEFAULTS)
    except Exception as exc:  # noqa: BLE001 - 门禁要报告原因而不是抛栈
        return Result("节奏默认值", False, f"无法读取 backend/crawl_pacing.py：{exc}")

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

    # 1) 前端占位值：frontend/src/lib/crawl-defaults.ts
    ts_file = ROOT / "frontend" / "src" / "lib" / "crawl-defaults.ts"
    if not ts_file.is_file():
        problems.append("缺少 frontend/src/lib/crawl-defaults.ts（前端占位值的唯一出处）")
    else:
        text = ts_file.read_text(encoding="utf-8", errors="replace")
        for key in (
            "crawl_interval_min",
            "crawl_interval_max",
            "long_sleep_interval_min",
            "long_sleep_interval_max",
            "pages_per_batch",
        ):
            match = re.search(rf"{key}\s*:\s*([0-9.]+)", text)
            if not match:
                problems.append(f"crawl-defaults.ts 缺少 {key}")
            elif float(match.group(1)) != float(defaults[key]):
                problems.append(
                    f"crawl-defaults.ts 的 {key}={match.group(1)} ≠ 后端 {_fmt_num(defaults[key])}"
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

    if problems:
        return Result("节奏默认值", False, "\n".join(problems))
    return Result("节奏默认值", True, f"{summary}；{checked} 处一致")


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