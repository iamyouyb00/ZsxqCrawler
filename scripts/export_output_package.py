#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""把本地 output 目录打包成可导入 ZsxqCrawler 的 ZIP 数据包。

打包逻辑直接复用后端导出接口：
- ``backend.main._build_export_manifest``
- ``backend.main._zip_directory_with_manifest``

因此生成的 ZIP 与应用内「导出全部数据」完全一致：根目录包含
``manifest.json``，业务数据位于 ``output/`` 下，并自动排除
``zsxq_config.db`` 及 SQLite 的 ``-wal`` / ``-shm`` 临时文件。

用法：
    .venv\\Scripts\\python.exe scripts\\export_output_package.py
    .venv\\Scripts\\python.exe scripts\\export_output_package.py --output dist/my_backup.zip
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _configure_stdio() -> None:
    """Windows 控制台默认可能是 GBK，提前切换为 UTF-8 避免 emoji 输出崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="将 output 目录打包为 ZsxqCrawler 可导入 ZIP（根目录含 manifest.json）"
    )
    parser.add_argument(
        "--source",
        default=None,
        help="待打包目录，默认使用后端配置的 output 目录",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="输出 ZIP 路径，默认 dist/zsxq_output_<时间戳>.zip",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="输出文件已存在时覆盖",
    )
    return parser.parse_args()


def _resolve_source(source_arg: Optional[str], backend_main: Any) -> str:
    if source_arg:
        source = Path(source_arg)
        if not source.is_absolute():
            source = PROJECT_ROOT / source
    else:
        source = Path(backend_main._get_output_dir())
    source = source.resolve()
    if not source.is_dir():
        raise SystemExit(f"待打包目录不存在: {source}")
    return str(source)


def _resolve_destination(output_arg: Optional[str]) -> Path:
    if output_arg:
        destination = Path(output_arg)
        if not destination.is_absolute():
            destination = PROJECT_ROOT / destination
    else:
        destination = PROJECT_ROOT / "dist" / (
            f"zsxq_output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        )
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination


def _archive_root(source: str, backend_main: Any) -> str:
    relative = os.path.relpath(source, backend_main.data_dir).replace("\\", "/")
    if not backend_main._is_safe_zip_path(relative) or relative.startswith(".."):
        return "output"
    return relative


def _build_manifest(source: str, archive_root: str, backend_main: Any) -> Dict[str, Any]:
    groups: List[Dict[str, str]] = backend_main._find_group_dirs_under_output(source)
    return backend_main._build_export_manifest("all_output", source, archive_root, groups)


def _validate_package(zip_path: Path, archive_root: str) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        if "manifest.json" not in names:
            raise RuntimeError("生成包缺少根目录 manifest.json")

        packaged_manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if packaged_manifest.get("app") != "ZsxqCrawler":
            raise RuntimeError("manifest.json 中的应用标识不正确")
        if packaged_manifest.get("export_type") != "all_output":
            raise RuntimeError("manifest.json 中的 export_type 不是 all_output")
        if not any(name.startswith(f"{archive_root}/") for name in names):
            raise RuntimeError(f"压缩包缺少 {archive_root}/ 数据根目录")

        forbidden = [
            name
            for name in names
            if os.path.basename(name) == "zsxq_config.db"
            or name.endswith(("-wal", "-shm"))
        ]
        if forbidden:
            raise RuntimeError(f"压缩包包含应排除的数据库文件: {forbidden[:3]}")

        group_ids = {str(group.get("group_id")) for group in packaged_manifest.get("groups", [])}
        for group_id in sorted(group_ids):
            expected_prefix = f"{archive_root}/databases/{group_id}/"
            if not any(name.startswith(expected_prefix) for name in names):
                raise RuntimeError(f"压缩包缺少社群 {group_id} 的数据目录")

    print(f"校验通过: {len(names)} 个条目, 社群 {len(group_ids)} 个, 根目录 {archive_root}/")


def main() -> int:
    _configure_stdio()
    args = _parse_args()

    from backend import main as backend_main

    source = _resolve_source(args.source, backend_main)
    destination = _resolve_destination(args.output)
    if destination.exists() and not args.force:
        raise SystemExit(f"输出文件已存在，如需覆盖请加 --force: {destination}")
    try:
        destination.relative_to(Path(source))
    except ValueError:
        pass
    else:
        raise SystemExit("输出 ZIP 不能放在待打包目录内部，否则会递归打包自身")

    archive_root = _archive_root(source, backend_main)
    manifest = _build_manifest(source, archive_root, backend_main)
    groups = manifest.get("groups", [])
    size_mb = manifest.get("data_size_bytes", 0) / (1024 * 1024)

    print(f"数据目录: {source}")
    print(f"输出文件: {destination}")
    print(f"归档根目录: {archive_root}/")
    print(f"社群数量: {len(groups)}")
    for group in groups:
        print(
            f"  - {group.get('group_id')} | {group.get('name')} | "
            f"话题 {group.get('topics_count', 0)} | 文件 {group.get('files_count', 0)}"
        )
    print(f"待压缩大小: {size_mb:.2f} MB")
    print("正在生成 ZIP（大文件可能需要数分钟）...")

    old_tempdir = tempfile.tempdir
    tempfile.tempdir = str(destination.parent)
    zip_path = None
    try:
        zip_path = backend_main._zip_directory_with_manifest(source, archive_root, manifest)
        _validate_package(Path(zip_path), archive_root)
        os.replace(zip_path, destination)
        zip_path = None
    finally:
        tempfile.tempdir = old_tempdir
        if zip_path and os.path.exists(zip_path):
            try:
                os.remove(zip_path)
            except OSError:
                pass

    print(f"打包完成: {destination} ({destination.stat().st_size / (1024 * 1024):.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
