# -*- coding: utf-8 -*-
"""「精华主题」与「必看专栏」的回归测试。

背景（实测取证）：

1. 精华主题只能从平台 ``topics?scope=digests`` 读取，返回话题带 ``digested=true``；
   用 ``scope=digest``（单数）等非法值会返回 ``code 19301``，说明这个 scope 是白名单而非模糊匹配。
2. 「必看专栏」**没有**可用的过滤接口：``/columns`` 对 ``scope=must_read``、``scope=__nonsense__``
   返回完全相同的全量结果，证明未知参数被忽略，因此必看只能做成**本机标记**。

这里约束五件事：
1. 必看列旧库能幂等迁移出 ``is_must_read`` 列；
2. 重新采集专栏（upsert）不会抹掉必看标记；
3. 必看清单是「整体覆盖」语义：取消勾选能清掉旧标记，未采集的专栏计入 missing；
4. 精华列表只返回 ``digested=1``，并按创建时间倒序；
5. 群统计返回本地精华数量，供列表角标使用。
"""

import importlib
import os
import sqlite3

import pytest


@pytest.fixture(scope="module")
def backend_main(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("digest_must_read")
    old_data = os.environ.get("ZSXQ_DATA_DIR")
    old_logs = os.environ.get("ZSXQ_LOG_DIR")
    os.environ["ZSXQ_DATA_DIR"] = str(data_dir)
    os.environ["ZSXQ_LOG_DIR"] = str(data_dir / "logs")
    try:
        yield importlib.import_module("backend.main")
    finally:
        if old_data is None:
            os.environ.pop("ZSXQ_DATA_DIR", None)
        else:
            os.environ["ZSXQ_DATA_DIR"] = old_data
        if old_logs is None:
            os.environ.pop("ZSXQ_LOG_DIR", None)
        else:
            os.environ["ZSXQ_LOG_DIR"] = old_logs


@pytest.fixture()
def columns_db(tmp_path):
    from backend.zsxq_columns_database import ZSXQColumnsDatabase

    db = ZSXQColumnsDatabase(str(tmp_path / "zsxq_columns_test.db"))
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def topics_db(tmp_path):
    from backend.zsxq_database import ZSXQDatabase

    db = ZSXQDatabase(str(tmp_path / "zsxq_topics_test.db"))
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------- 必看专栏


def test_migration_adds_must_read_column_idempotently(tmp_path):
    """旧库（无 is_must_read 列）打开后应自动补列，重复打开不报错。"""
    from backend.zsxq_columns_database import ZSXQColumnsDatabase

    db_path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE columns (
            column_id INTEGER PRIMARY KEY,
            group_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            cover_url TEXT,
            topics_count INTEGER DEFAULT 0,
            create_time TEXT,
            last_topic_attach_time TEXT,
            imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "INSERT INTO columns (column_id, group_id, name, topics_count) VALUES (1, 999, '旧专栏', 3)"
    )
    conn.commit()
    conn.close()

    for _ in range(2):
        db = ZSXQColumnsDatabase(db_path)
        try:
            columns = db.get_columns(999)
        finally:
            db.close()

    assert len(columns) == 1
    assert columns[0]["name"] == "旧专栏"
    assert columns[0]["is_must_read"] is False


def test_reimport_column_keeps_must_read_flag(columns_db):
    """重新采集专栏走 upsert：元数据刷新，但本机必看标记必须保留。"""
    columns_db.insert_column(999, {"column_id": 11, "name": "专栏A", "statistics": {"topics_count": 2}})
    result = columns_db.set_must_read_columns(999, ["11"])
    assert result["marked"] == 1

    # 模拟再次采集：同名专栏、文章数变了
    columns_db.insert_column(999, {"column_id": 11, "name": "专栏A（改名）", "statistics": {"topics_count": 5}})

    columns = columns_db.get_columns(999)
    assert len(columns) == 1
    assert columns[0]["name"] == "专栏A（改名）"
    assert columns[0]["topics_count"] == 5
    assert columns[0]["is_must_read"] is True, "重新采集不应抹掉必看标记"


def test_set_must_read_overwrites_previous_selection(columns_db):
    """整体覆盖语义：取消勾选的专栏会被清零，新增的会被点亮。"""
    for cid in (21, 22, 23):
        columns_db.insert_column(999, {"column_id": cid, "name": f"专栏{cid}", "statistics": {"topics_count": 1}})

    columns_db.set_must_read_columns(999, ["21", "22"])
    marked = {c["column_id"] for c in columns_db.get_columns(999) if c["is_must_read"]}
    assert marked == {"21", "22"}

    result = columns_db.set_must_read_columns(999, ["22", "23"])
    assert result["marked"] == 2
    assert result["cleared"] == 1
    marked = {c["column_id"] for c in columns_db.get_columns(999) if c["is_must_read"]}
    assert marked == {"22", "23"}

    columns_db.set_must_read_columns(999, [])
    assert not any(c["is_must_read"] for c in columns_db.get_columns(999))


def test_set_must_read_reports_missing_columns(columns_db):
    """未采集（本地不存在）的 column_id 计入 missing，不影响已存在的标记。"""
    columns_db.insert_column(999, {"column_id": 31, "name": "已采集", "statistics": {"topics_count": 1}})
    result = columns_db.set_must_read_columns(999, ["31", "999999"])
    assert result["marked"] == 1
    assert result["missing"] == 1


def test_get_column_reports_must_read_flag(columns_db):
    columns_db.insert_column(999, {"column_id": 41, "name": "单查", "statistics": {"topics_count": 0}})
    columns_db.set_must_read_columns(999, ["41"])
    column = columns_db.get_column(41)
    assert column is not None
    assert column["is_must_read"] is True


# ---------------------------------------------------------------- 精华主题


def _insert_topic(conn, topic_id, group_id, title, create_time, digested, topic_type="talk", text=""):
    conn.execute(
        "INSERT INTO topics (topic_id, group_id, type, title, create_time, digested, sticky) "
        "VALUES (?, ?, ?, ?, ?, ?, 0)",
        (topic_id, group_id, topic_type, title, create_time, 1 if digested else 0),
    )
    if topic_type == "talk":
        conn.execute(
            "INSERT INTO talks (topic_id, owner_user_id, text) VALUES (?, NULL, ?)",
            (topic_id, text),
        )


def test_get_digest_topics_only_returns_digested_topics(topics_db):
    conn = topics_db.conn
    _insert_topic(conn, 1, 555, "精华-旧", "2025-01-01T00:00:00", True)
    _insert_topic(conn, 2, 555, "普通", "2025-06-01T00:00:00", False)
    _insert_topic(conn, 3, 555, "精华-新", "2026-01-01T00:00:00", True)
    _insert_topic(conn, 4, 666, "别的群精华", "2026-02-01T00:00:00", True)
    conn.commit()

    result = topics_db.get_digest_topics(555, page=1, per_page=20)
    titles = [item["title"] for item in result["topics"]]
    assert titles == ["精华-新", "精华-旧"], "只返回本群 digested=1，并按创建时间倒序"
    assert result["pagination"]["total"] == 2
    assert topics_db.count_digest_topics(555) == 2
    assert topics_db.count_digest_topics(666) == 1


def test_digest_topics_pagination_and_flags(topics_db):
    conn = topics_db.conn
    for index in range(5):
        _insert_topic(
            conn, 100 + index, 777, f"精华{index}", f"2026-0{index + 1}-01T00:00:00", True
        )
    conn.commit()

    page1 = topics_db.get_digest_topics(777, page=1, per_page=2)
    page2 = topics_db.get_digest_topics(777, page=2, per_page=2)

    assert len(page1["topics"]) == 2
    assert page1["pagination"]["pages"] == 3
    assert page1["topics"][0]["digested"] is True
    assert {t["topic_id"] for t in page1["topics"]}.isdisjoint(
        {t["topic_id"] for t in page2["topics"]}
    ), "分页不应重复"


def test_count_digest_topics_tolerates_missing_db(backend_main, tmp_path):
    """库不存在时也不应抛异常（群统计接口要能降级返回 0）。"""
    from backend.zsxq_database import ZSXQDatabase

    db = ZSXQDatabase(str(tmp_path / "empty.db"))
    try:
        assert db.count_digest_topics(123) == 0
    finally:
        db.close()