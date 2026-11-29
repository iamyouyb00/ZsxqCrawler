# -*- coding: utf-8 -*-
"""下载文件名净化与落地路径收敛的回归测试。"""

import os
from types import SimpleNamespace

import pytest

from backend.download_paths import (
    download_path_candidates,
    is_within_directory,
    resolve_download_path,
    safe_download_filename,
    with_conflict_suffix,
)
from backend.zsxq_file_downloader import ZSXQFileDownloader

RESERVED = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


@pytest.mark.parametrize("raw", ["..", ".", "...", "  ..  ", "/", "\\", "///"])
def test_safe_filename_rejects_path_only_names(raw):
    result = safe_download_filename(raw, fallback="file_7")
    assert result == "file_7"
    assert "/" not in result and "\\" not in result


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Windows\\system32\\cmd.exe", "cmd.exe"),
        ("a/b/../c.txt", "c.txt"),
        ("/abs/path/report.pdf", "report.pdf"),
    ],
)
def test_safe_filename_keeps_only_basename(raw, expected):
    assert safe_download_filename(raw) == expected


@pytest.mark.parametrize("raw", ["CON", "con", "NUL", "com1", "LPT9", "aux.txt", "NUL.dat"])
def test_safe_filename_escapes_windows_reserved_names(raw):
    result = safe_download_filename(raw)
    stem = result.split(".")[0]
    # 命中保留名时以 `_` 前缀转义，保证 Windows 可以创建
    assert stem.startswith("_")
    assert stem[1:].upper() in RESERVED


def test_safe_filename_strips_trailing_dots_and_spaces():
    assert safe_download_filename("report.pdf.   ") == "report.pdf"
    assert safe_download_filename("  name.txt  ") == "name.txt"


def test_safe_filename_truncates_but_keeps_extension():
    result = safe_download_filename("长" * 400 + ".pdf", max_length=40)
    assert len(result) <= 40
    assert result.endswith(".pdf")


def test_safe_filename_keeps_chinese_and_common_symbols():
    # 空格不在允许字符集内（与历史实现一致），其余中文与符号保留
    assert safe_download_filename("第1章（导言）- 副本[1].docx") == "第1章（导言）-副本[1].docx"


def test_safe_filename_strips_control_characters():
    assert safe_download_filename("a\x00b\x1fc.txt") == "abc.txt"


@pytest.mark.parametrize("raw", ["../escape.txt", "..", "/etc/passwd", "C:\\x\\y.txt", "foo/../bar"])
def test_resolve_download_path_stays_inside_directory(tmp_path, raw):
    path = resolve_download_path(str(tmp_path), raw, file_id=1)
    assert is_within_directory(str(tmp_path), path)
    assert os.path.dirname(os.path.abspath(path)) == os.path.abspath(str(tmp_path))


def test_download_path_candidates_include_conflict_variant(tmp_path):
    candidates = download_path_candidates(str(tmp_path), "report.pdf", file_id=42)
    assert candidates[0] == resolve_download_path(str(tmp_path), "report.pdf", 42)
    assert len(candidates) == 2
    assert candidates[1].endswith("report__42.pdf")


@pytest.mark.parametrize(
    "name,suffix,expected",
    [("data.tar.gz", 9, "data.tar__9.gz"), ("noext", 9, "noext__9")],
)
def test_with_conflict_suffix_keeps_extension(name, suffix, expected):
    assert with_conflict_suffix(name, suffix) == expected


def make_downloader(tmp_path, payload=b"abc"):
    downloader = ZSXQFileDownloader.__new__(ZSXQFileDownloader)
    downloader.download_dir = str(tmp_path)
    downloader.log = lambda message: None
    downloader.check_stop = lambda: False
    downloader.get_download_url = lambda file_id: "https://file.zsxq.com/a"
    downloader.cookie = "session=secret"
    downloader.group_id = "1"
    downloader.download_count = 0
    downloader.current_batch_count = 0
    downloader._apply_download_intervals = lambda: None
    downloader.file_db = None
    response = SimpleNamespace(
        status_code=200,
        headers={"content-length": str(len(payload))},
        iter_content=lambda chunk_size=8192: iter([payload]),
        close=lambda: None,
    )
    downloader.session = SimpleNamespace(get=lambda *args, **kwargs: response)
    return downloader


def test_download_traversal_name_writes_inside_download_dir(tmp_path):
    downloader = make_downloader(tmp_path)
    assert downloader.download_file({"file": {"id": 5, "name": "../../escape.txt", "size": 3}}) is True
    assert sorted(item.name for item in tmp_path.iterdir()) == ["escape.txt"]
    assert not list(tmp_path.parent.glob("escape*"))


@pytest.mark.parametrize("raw_name", ["CON", "nul", "aux.txt"])
def test_reserved_names_are_downloadable(tmp_path, raw_name):
    downloader = make_downloader(tmp_path)
    assert downloader.download_file({"file": {"id": 3, "name": raw_name, "size": 3}}) is True
    written = [item.name for item in tmp_path.iterdir()]
    assert written and written[0].startswith("_")


def test_registered_local_path_is_reused(tmp_path):
    """升级后文件名规则变化时，数据库已登记且仍在目录内的路径优先沿用。"""
    previous = tmp_path / "旧名字.txt"
    previous.write_bytes(b"abc")
    downloader = make_downloader(tmp_path)
    downloader.file_db = SimpleNamespace(
        cursor=SimpleNamespace(execute=lambda *args, **kwargs: SimpleNamespace(fetchone=lambda: (str(previous),)))
    )
    resolved = downloader._resolve_download_target(11, "新名字.txt", 3)
    assert resolved == str(previous)
    assert downloader.download_file({"file": {"id": 11, "name": "新名字.txt", "size": 3}}) == "skipped"


def test_registered_path_outside_download_dir_is_ignored(tmp_path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_bytes(b"abc")
    downloader = make_downloader(tmp_path)
    downloader.file_db = SimpleNamespace(
        cursor=SimpleNamespace(execute=lambda *args, **kwargs: SimpleNamespace(fetchone=lambda: (str(outside),)))
    )
    resolved = downloader._resolve_download_target(12, "report.txt", 3)
    assert resolved == os.path.join(str(tmp_path), "report.txt")


def test_conflicting_local_path_gets_id_suffix(tmp_path):
    """同一路径已属于其他 file_id 时追加 ID 后缀，避免互相覆盖。"""
    occupied = tmp_path / "report.txt"
    occupied.write_bytes(b"xxxx")
    downloader = make_downloader(tmp_path)

    def fake_execute(sql, params=()):
        if "SELECT file_id FROM files" in sql:
            return SimpleNamespace(fetchone=lambda: (999,))
        return SimpleNamespace(fetchone=lambda: None)

    downloader.file_db = SimpleNamespace(cursor=SimpleNamespace(execute=fake_execute))
    resolved = downloader._resolve_download_target(13, "report.txt", 3)
    assert resolved == os.path.join(str(tmp_path), "report__13.txt")
    assert occupied.read_bytes() == b"xxxx"