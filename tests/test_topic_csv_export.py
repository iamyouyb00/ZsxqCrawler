# -*- coding: utf-8 -*-
"""话题表格（CSV）导出回归。

锁住四件事：
1. 表头与数据行同宽（列错位是这类导出最典型的 bug，且肉眼难发现）；
2. 带 UTF-8 BOM，Excel 双击不乱码；
3. 范围/搜索/标签口径与 PDF/Word 导出完全一致（复用同一 `_resolve_pdf_topic_ids`）；
4. 无匹配话题时返回 404，而不是给一个只有表头的空文件。
"""

from __future__ import annotations

import csv
import io

import pytest
from fastapi import HTTPException

from backend import topic_routes
from backend.zsxq_database import ZSXQDatabase


def _topic(topic_id: int, text: str, title: str = "话题") -> dict:
    return {
        "topic_id": topic_id,
        "type": "talk",
        "create_time": "2026-01-01T00:00:00.000+0800",
        "title": title,
        "group": {"group_id": 999, "name": "测试群"},
        "talk": {"owner": {"user_id": 42, "name": "作者"}, "text": text},
    }


@pytest.fixture()
def topics_db(tmp_path, monkeypatch):
    path = str(tmp_path / "zsxq_topics_999.db")
    db = ZSXQDatabase(path)
    db.import_topic_data(_topic(1, "第一行正文\n带换行"), atomic=True)
    db.import_topic_data(_topic(2, "第二行正文"), atomic=True)
    # import_topic_data 只在 SAVEPOINT 内写，提交由调用方（采集的批量入库）负责；
    # 导出端点会另开连接读，所以这里必须显式提交，否则新连接看不到这两条。
    db.conn.commit()
    db.close()

    def _open(_group_id: str):
        return ZSXQDatabase(path)

    monkeypatch.setattr(topic_routes, "_open_local_topics_db", _open)
    return path


def _parse(payload) -> list:
    response = topic_routes.export_topics_csv(payload)
    body = bytes(response.body)
    assert body.startswith(b"\xef\xbb\xbf"), "缺少 UTF-8 BOM，Excel 打开会乱码"
    text = body.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_csv_columns_aligned_and_bom(topics_db):
    rows = _parse(topic_routes.TopicsTableExportRequest(group_id="999", mode="all"))
    assert rows[0] == topic_routes.CSV_HEADERS
    assert len(rows) == 3
    # 每一行都必须和表头同宽，否则 Excel 会整体错列
    assert {len(row) for row in rows} == {len(topic_routes.CSV_HEADERS)}
    # 两条 create_time 相同，顺序不稳定，这里只校验集合与各列内容
    assert {row[0] for row in rows[1:]} == {"1", "2"}
    assert {row[1] for row in rows[1:]} == {"talk"}
    assert {row[3] for row in rows[1:]} == {"42"}


def test_csv_summary_is_single_line(topics_db):
    rows = _parse(topic_routes.TopicsTableExportRequest(group_id="999", mode="all"))
    summary_index = topic_routes.CSV_HEADERS.index("正文摘要")
    summaries = [row[summary_index] for row in rows[1:]]
    assert "第一行正文 带换行" in summaries
    assert all("\n" not in value for value in summaries)


def test_csv_honours_search_scope(topics_db):
    rows = _parse(
        topic_routes.TopicsTableExportRequest(group_id="999", mode="all", search="第二行")
    )
    assert len(rows) == 2
    assert rows[1][0] == "2"


def test_csv_first_mode_limits_rows(topics_db):
    rows = _parse(
        topic_routes.TopicsTableExportRequest(group_id="999", mode="first", count=1)
    )
    assert len(rows) == 2


def test_csv_raises_404_when_nothing_matches(topics_db):
    with pytest.raises(HTTPException) as excinfo:
        topic_routes.export_topics_csv(
            topic_routes.TopicsTableExportRequest(group_id="999", mode="all", search="不存在的词")
        )
    assert excinfo.value.status_code == 404