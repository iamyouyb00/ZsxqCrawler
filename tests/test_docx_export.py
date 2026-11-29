# -*- coding: utf-8 -*-
"""Word(.docx) 导出：正文、图片内嵌与图片解析优先级。"""

import io
import sqlite3
import zipfile

from backend import image_blob_store
from backend.zsxq_docx_exporter import build_topics_docx, clean_text


def _png_bytes() -> bytes:
    """生成一张 2x2 的真实 PNG，避免用假字节干扰 docx 图片解析。"""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _topic_detail(images=None, comments=None):
    detail = {
        "topic_id": "123456789",
        "type": "talk",
        "create_time": "2026-11-29T10:00:00.000+0800",
        "likes_count": 3,
        "comments_count": 1,
        "title": "测试话题标题",
        "talk": {
            "owner": {"name": "作者甲"},
            "text": "<p>第一段</p><p>第二段</p>",
            "images": images or [],
            "files": [{"name": "附件.pdf", "size": 2048}],
        },
        "show_comments": comments or [],
    }
    return detail


def _docx_xml(raw: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_clean_text_keeps_emoji_but_drops_control_chars():
    # docx 支持完整 Unicode，不应像 PDF 那样丢掉 emoji
    assert "🚀" in clean_text("<p>发射 🚀</p>")
    assert "\x00" not in clean_text("a\x00b")
    assert clean_text("<p>x</p><p>y</p>") == "x\n\ny"


def test_docx_contains_topic_text_and_metadata():
    raw = build_topics_docx([_topic_detail()], group_id="888", include_images=False)
    xml = _docx_xml(raw)
    for expected in ("测试话题标题", "第一段", "作者甲", "附件.pdf", "888"):
        assert expected in xml, expected
    # 默认是 zip 容器（docx 本质是 zip）
    assert raw[:2] == b"PK"


def test_images_are_embedded_into_document():
    resolver_calls = []

    def resolver(image):
        resolver_calls.append(image.get("image_id"))
        return _png_bytes(), "image/png"

    raw = build_topics_docx(
        [_topic_detail(images=[{"image_id": 1, "original": {"url": "https://x/1.png"}}])],
        group_id="888",
        include_images=True,
        image_resolver=resolver,
    )
    assert resolver_calls == [1]
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
    assert media, "图片未嵌入 docx"


def test_include_images_false_skips_resolver():
    calls = []

    def resolver(image):
        calls.append(image)
        return _png_bytes(), "image/png"

    raw = build_topics_docx(
        [_topic_detail(images=[{"image_id": 1, "original": {"url": "https://x/1.png"}}])],
        group_id="888",
        include_images=False,
        image_resolver=resolver,
    )
    assert calls == []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert not [n for n in archive.namelist() if n.startswith("word/media/")]


def test_broken_image_does_not_break_export():
    def resolver(image):
        return b"not-an-image", "image/png"

    raw = build_topics_docx(
        [_topic_detail(images=[{"image_id": 1, "original": {"url": "https://x/1.png"}}])],
        group_id="888",
        include_images=True,
        image_resolver=resolver,
    )
    # 图片失败时正文仍应完整
    assert "测试话题标题" in _docx_xml(raw)


def test_comments_rendered_when_enabled():
    comments = [{
        "owner": {"name": "评论者乙"},
        "text": "<p>这是一条评论</p>",
        "create_time": "2026-11-29T11:00:00.000+0800",
        "replied_comments": [{"owner": {"name": "回复者丙"}, "text": "回复内容"}],
    }]
    raw = build_topics_docx([_topic_detail(comments=comments)], group_id="888", include_comments=True)
    xml = _docx_xml(raw)
    assert "评论者乙" in xml
    assert "这是一条评论" in xml
    assert "回复者丙" in xml


def test_no_topics_produces_valid_document():
    raw = build_topics_docx([], group_id="888")
    assert "未找到可导出的话题" in _docx_xml(raw)


def test_blob_lookup_prefers_database_over_remote(tmp_path, monkeypatch):
    """图片解析器必须先查数据库 BLOB，命中时不应发起远程下载。"""
    from backend import main as backend_main

    db_path = tmp_path / "zsxq_topics_888.db"
    conn = sqlite3.connect(str(db_path))
    # migrate_images_columns 只做扩列，不会建表，先按真实 schema 建出 images
    conn.execute(
        "CREATE TABLE IF NOT EXISTS images ("
        "image_id INTEGER PRIMARY KEY, original_url TEXT, large_url TEXT, thumbnail_url TEXT)"
    )
    image_blob_store.migrate_images_columns(conn)
    conn.execute(
        "INSERT OR REPLACE INTO images (image_id, original_url, image_data, content_type, stored_size) "
        "VALUES (?, ?, ?, ?, ?)",
        (42, "https://x/42.png", _png_bytes(), "image/png", 100),
    )
    conn.commit()
    conn.close()

    class _PathManager:
        def get_topics_db_path(self, *_args, **_kwargs):
            return str(db_path)

        def get_files_db_path(self, *_args, **_kwargs):
            return ""

        def get_columns_db_path(self, *_args, **_kwargs):
            return ""

    remote_calls = []

    class _Cache:
        def download_and_cache(self, url, timeout=0):
            remote_calls.append(url)
            return False, None, "should not be called"

    monkeypatch.setattr(backend_main, "get_db_path_manager", lambda: _PathManager())
    monkeypatch.setattr(backend_main, "get_image_cache_manager", lambda _gid: _Cache())

    resolver = backend_main._topic_image_bytes_resolver("888")
    result = resolver({"image_id": 42, "original": {"url": "https://x/42.png"}})

    assert result is not None
    raw, content_type = result
    assert raw[:4] == b"\x89PNG"
    assert content_type == "image/png"
    assert remote_calls == []


def test_remote_fallback_used_when_blob_missing(tmp_path, monkeypatch):
    """BLOB 未命中时回退远程，并复用本地缓存文件。"""
    from backend import main as backend_main

    image_file = tmp_path / "cached.png"
    image_file.write_bytes(_png_bytes())

    class _PathManager:
        def get_topics_db_path(self, *_a, **_k):
            return ""

        def get_files_db_path(self, *_a, **_k):
            return ""

        def get_columns_db_path(self, *_a, **_k):
            return ""

    remote_calls = []

    class _Cache:
        def download_and_cache(self, url, timeout=0):
            remote_calls.append(url)
            return True, str(image_file), None

    monkeypatch.setattr(backend_main, "get_db_path_manager", lambda: _PathManager())
    monkeypatch.setattr(backend_main, "get_image_cache_manager", lambda _gid: _Cache())

    resolver = backend_main._topic_image_bytes_resolver("888")
    result = resolver({"image_id": 99, "original": {"url": "https://x/99.png"}})

    assert result is not None
    assert result[0][:4] == b"\x89PNG"
    assert remote_calls == ["https://x/99.png"]


def test_export_document_router_switches_format():
    """同一份详情能按 format 产出 pdf/docx 两种字节流。"""
    from backend import main as backend_main

    payload_pdf = backend_main.TopicsPdfExportRequest(group_id="888", format="pdf")
    payload_docx = backend_main.TopicsPdfExportRequest(group_id="888", format="docx")

    pdf_bytes, pdf_ext, pdf_media = backend_main._build_export_document(
        [_topic_detail()], payload_pdf, "888"
    )
    docx_bytes, docx_ext, docx_media = backend_main._build_export_document(
        [_topic_detail()], payload_docx, "888"
    )

    assert pdf_ext == "pdf"
    assert pdf_bytes[:4] == b"%PDF"
    assert docx_ext == "docx"
    assert docx_bytes[:2] == b"PK"
    assert "wordprocessingml" in docx_media