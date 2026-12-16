# -*- coding: utf-8 -*-
"""平台风控（code=1059）日志分析：回答「限流到底多严重、修复后有没有变好」。

只读日志文件，不连数据库、不发任何平台请求。

输出四组数字：

1. **1059 事件数**：按小时、按来源函数（哪个入口在触发风控）；
2. **风控簇**：相邻事件间隔 ≤ ``--cluster-gap`` 秒（默认 60）的归为一簇，
   簇的大小直接反映「被拦之后还在继续敲」的严重程度；
3. **簇内活跃度**：每簇首个事件后 60 秒内的本地 API 请求数——
   修复前这个数字很大（说明冷却窗口里照常干活），修复后应显著下降；
4. **窗口对比**：用 ``--since`` 切一段（例如新版本部署时间），和之前做对照。

典型用法：

    python scripts/diagnostics/diag_rate_limit.py --log "%APPDATA%\\zsxq-crawler-desktop\\output\\logs\\2026\\12\\15\\app.log"
    python scripts/diagnostics/diag_rate_limit.py --log app.log --since "11:08" --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.(\d{3})")
CODE_1059_RE = re.compile(r"code\s*[=:]\s*1059")
SOURCE_RE = re.compile(r"backend\.([a-zA-Z_0-9]+):([a-zA-Z_0-9]+):")
PATH_RE = re.compile(r"path=(/[^\s]+)")
# uvicorn 访问日志是 '"GET /api/xxx HTTP/1.1" 200'，没有 path= 前缀，两种都要认
ACCESS_RE = re.compile(r'"(?:GET|POST|PUT|DELETE|PATCH|HEAD) (/\S+) HTTP/1\.\d"')
# 1059 之后仍在出网的旁证：图片入库进度、账号群检测、收藏同步
ACTIVITY_MARKERS = (
    "已处理",
    "刷新",
    "获取账号群",
    "账号群组检测",
    "平台收藏",
    "文件列表",
    "精华主题",
)


@dataclass
class RateLimitEvent:
    ts: float
    clock: str
    source: str
    message: str


@dataclass
class Report:
    total_lines: int = 0
    events: List[RateLimitEvent] = field(default_factory=list)
    api_requests: List[float] = field(default_factory=list)
    activity: List[float] = field(default_factory=list)

    def by_hour(self) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for event in self.events:
            hour = event.clock[:13]
            result[hour] = result.get(hour, 0) + 1
        return dict(sorted(result.items()))

    def unique_events(self) -> List[RateLimitEvent]:
        """同一次 1059 会被 2~3 行日志提到（冷却登记 + 检测失败 + 降级提示）。

        按「同一秒」去重：一串连续引用只算一次风控。
        """
        seen = set()
        unique = []
        for event in self.events:
            if event.clock in seen:
                continue
            seen.add(event.clock)
            unique.append(event)
        return unique

    def by_source(self) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for event in self.events:
            result[event.source] = result.get(event.source, 0) + 1
        return dict(sorted(result.items(), key=lambda kv: (-kv[1], kv[0])))

    def clusters(self, gap_seconds: float = 60.0) -> List[List[RateLimitEvent]]:
        clusters: List[List[RateLimitEvent]] = []
        for event in self.events:
            if clusters and event.ts - clusters[-1][-1].ts <= gap_seconds:
                clusters[-1].append(event)
            else:
                clusters.append([event])
        return clusters

    def summary(self, gap_seconds: float = 60.0) -> Dict[str, Any]:
        clusters = self.clusters(gap_seconds)
        biggest = max((len(c) for c in clusters), default=0)
        return {
            "total_lines": self.total_lines,
            "events": len(self.events),
            "unique_events": len(self.unique_events()),
            "hours": self.by_hour(),
            "sources": self.by_source(),
            "clusters": len(clusters),
            "cluster_sizes": [len(c) for c in clusters],
            "biggest_cluster": biggest,
            "api_requests": len(self.api_requests),
        }


def _to_epoch(clock: str) -> float:
    """把 'YYYY-MM-DD HH:MM:SS' 转成秒级时间戳（不依赖本地时区配置）。"""
    from datetime import datetime

    try:
        return datetime.strptime(clock, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return 0.0


def is_rate_limit_line(line: str) -> bool:
    """判断一行是不是真的 1059 事件。

    日志里有些普通行也会出现 "1059" 字样（例如配置值、端口、测试输出），
    只认 ``code=1059`` 或与「风控/限流/重试」同现的 1059。
    """
    if "1059" not in line:
        return False
    if CODE_1059_RE.search(line):
        return True
    return any(marker in line for marker in ("风控", "限流", "命中全局重试错误码"))


def parse_lines(lines: Iterable[str], cluster_gap: float = 60.0) -> Report:
    report = Report()
    for line in lines:
        stripped = line.rstrip("\n")
        if not stripped:
            continue
        report.total_lines += 1
        match = TS_RE.match(stripped)
        if not match:
            continue
        clock = match.group(1)
        epoch = _to_epoch(clock)

        if is_rate_limit_line(stripped):
            source_match = SOURCE_RE.search(stripped)
            source = (
                f"{source_match.group(1)}.{source_match.group(2)}"
                if source_match
                else "unknown"
            )
            report.events.append(
                RateLimitEvent(ts=epoch, clock=clock, source=source, message=stripped[:200])
            )
            continue

        if PATH_RE.search(stripped) or ACCESS_RE.search(stripped):
            report.api_requests.append(epoch)
        elif any(marker in stripped for marker in ACTIVITY_MARKERS):
            report.activity.append(epoch)

    report.events.sort(key=lambda e: e.ts)
    report.api_requests.sort()
    report.activity.sort()
    return report


def count_within(timestamps: Sequence[float], start: float, end: float) -> int:
    """统计 [start, end] 内的时间戳个数（timestamps 已排序）。"""
    import bisect

    left = bisect.bisect_left(timestamps, start)
    right = bisect.bisect_right(timestamps, end)
    return right - left


def cluster_activity(report: Report, window: float = 60.0) -> List[Dict[str, Any]]:
    """每个风控簇：首个事件后 window 秒内，本地 API 请求数与后台活动条数。"""
    result = []
    for cluster in report.clusters(window):
        start = cluster[0].ts
        end = start + window
        result.append(
            {
                "start": cluster[0].clock,
                "size": len(cluster),
                "sources": sorted({e.source for e in cluster}),
                "api_requests_after": count_within(report.api_requests, start, end),
                "background_activity_after": count_within(report.activity, start, end),
            }
        )
    return result


def format_report(report: Report, cluster_gap: float = 60.0) -> str:
    summary = report.summary(cluster_gap)
    lines = [
        f"总行数: {summary['total_lines']}",
        f"1059: {summary['unique_events']} 次风控（提及行 {summary['events']} 行）"
        f"  风控簇: {summary['clusters']}  最大簇: {summary['biggest_cluster']}",
        "",
        "按小时:",
    ]
    if summary["hours"]:
        for hour, count in summary["hours"].items():
            lines.append(f"  {hour}:00  {count}")
    else:
        lines.append("  （无）")

    lines.append("")
    lines.append("按来源:")
    if summary["sources"]:
        for source, count in summary["sources"].items():
            lines.append(f"  {source}: {count}")
    else:
        lines.append("  （无）")

    lines.append("")
    lines.append(f"风控簇明细（间隔 ≤{cluster_gap:g}s 归为一簇）:")
    details = cluster_activity(report, cluster_gap)
    if not details:
        lines.append("  （无）")
    for item in details:
        sources = "、".join(item["sources"][:3])
        lines.append(
            f"  {item['start']}  事件 {item['size']} 次  来源 {sources}"
            f"  | 其后 60s 内本地请求 {item['api_requests_after']} 次、后台活动 {item['background_activity_after']} 条"
        )
    return "\n".join(lines)


def filter_since(lines: Iterable[str], since: Optional[str]) -> List[str]:
    """按 'HH:MM' 或 'YYYY-MM-DD HH:MM' 截取；给的是时钟而不是日期时，只在当天内过滤。"""
    if not since:
        return list(lines)
    picked = []
    for line in lines:
        match = TS_RE.match(line)
        if not match:
            continue
        clock = match.group(1)
        if " " in since:
            if clock >= since:
                picked.append(line)
        else:
            if clock[11:16] >= since:
                picked.append(line)
    return picked


def default_log_path() -> Optional[Path]:
    """取默认数据目录下最新一天的系统日志。"""
    import os

    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    log_root = Path(appdata) / "zsxq-crawler-desktop" / "output" / "logs"
    if not log_root.exists():
        return None
    candidates = sorted(log_root.glob("*/*/*/app.log"))
    return candidates[-1] if candidates else None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="分析 1059 风控日志")
    parser.add_argument("--log", help="app.log 路径，缺省取数据目录下最新一天")
    parser.add_argument("--since", help="只看某个时间之后的记录，如 11:08 或 '2026-12-15 11:08'")
    parser.add_argument("--cluster-gap", type=float, default=60.0, help="风控簇的间隔阈值（秒）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    log_path = Path(args.log) if args.log else default_log_path()
    if not log_path or not log_path.exists():
        print("找不到日志文件，请用 --log 指定", file=sys.stderr)
        return 2

    with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
        lines = filter_since(handle, args.since)

    report = parse_lines(lines, args.cluster_gap)
    if args.json:
        payload = report.summary(args.cluster_gap)
        payload["clusters_detail"] = cluster_activity(report, args.cluster_gap)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"日志: {log_path}")
        if args.since:
            print(f"起点: {args.since}")
        print(format_report(report, args.cluster_gap))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())