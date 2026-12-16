"""话题域：话题列表/详情/导出（md、pdf、docx）/刷新/评论/删除/标签/群话题分页。

第九刀从 `backend/main.py` 搬出（20 个对象、约 925 行）。搬移口径与前面各刀一致：
本模块**不 import backend.main**，只用独立模块 + `configure()` 注入的 2 项 main 侧能力：

| 注入项 | 为什么必须由 main 提供 |
|--------|------------------------|
| `download_topic_archive_response` | 与群导出（`/api/groups/{id}/export`）、专栏导出共用同一个 ZIP 响应构造，main 侧还有调用点 |
| `remove_sqlite_file` | `DELETE /api/groups/{id}/topics` 与「删除群」共用同一份 sqlite 文件清理逻辑 |

未装配就调用会抛 `RuntimeError`，不会静默跑空实现。测试侧 patch 目标要打 **本模块**
（`backend.topic_routes.X`），打 `backend.main` 只会改别名、内部调用不受影响。
"""
from . import image_blob_store as image_blob_module
from . import rate_limit_guard
from . import topic_search
# 话题图片任务状态的真值在 topic_image_state（与 image_routes 同一份 dict）：
# 读状态不必依赖整个图片域（secure proxy、BLOB 回填都在那边）。
from .topic_image_state import active_topic_image_jobs
from .archive_utils import get_output_dir as _get_output_dir
from .crawl_helpers import (
    _download_markdown_response,
    _note_rate_limit,
    _open_local_topics_db,
    _validate_public_https_url,
    async_requests_get,
)
from .crawler_registry import get_crawler, get_crawler_for_group
from .db_path_manager import get_db_path_manager
from .image_routes import _clear_group_image_cache, _topic_image_bytes_resolver
from .license_routes import require_export_license
from .logger_config import log_info, log_warning
from .runtime_state import (
    _group_mutations_in_progress,
    bump_data_revision,
    current_tasks,
    task_state_lock,
)
from .task_runtime import (
    _ensure_no_active_group_task,
    _spawn_task_worker,
    add_task_log,
    create_task,
    is_task_stopped,
    update_task,
)
from .validators import validate_pagination
from .zsxq_database import ZSXQDatabase
from .zsxq_retry import normalize_error_code
from .zsxq_docx_exporter import build_topics_docx
from .zsxq_markdown_exporter import (
    article_html_to_markdown,
    safe_filename,
    topic_detail_to_markdown,
)
from .zsxq_pdf_exporter import build_topics_pdf
from datetime import datetime
import math
from fastapi import APIRouter
from fastapi import Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urljoin
import asyncio
import csv
import io
import os
import re
import requests

router = APIRouter()


# ---------------------------------------------------------------------------
# main 侧能力注入（未装配即抛 RuntimeError，避免静默跑空实现）
# ---------------------------------------------------------------------------
_DEPS: Dict[str, Any] = {}


def _not_configured(name: str):
    def _raise(*_args: Any, **_kwargs: Any):
        raise RuntimeError(f"topic_routes.{name} 未装配：main 启动时需要 configure(...)")

    return _raise



class TopicsPdfExportRequest(BaseModel):
    group_id: str = Field(..., description="群组ID")
    mode: Literal["selected", "first", "all"] = Field(default="selected", description="打印范围")
    topic_ids: List[str] = Field(default_factory=list, max_length=5000, description="选中话题ID列表")
    count: Optional[int] = Field(default=None, ge=1, le=5000, description="打印最新前N个话题")
    search: Optional[str] = Field(default=None, description="按当前搜索词筛选打印范围")
    tag_id: Optional[int] = Field(default=None, description="按当前标签筛选打印范围")
    include_comments: bool = Field(default=True, description="是否包含话题下的回答/评论")
    format: Literal["pdf", "docx"] = Field(default="pdf", description="导出格式：pdf 或 docx")
    include_images: bool = Field(default=False, description="是否把话题图片嵌入文档（仅 docx 支持）")

    @field_validator("group_id", mode="before")
    @classmethod
    def _normalize_group_id(cls, value: Any) -> Any:
        """前端可能以 JSON 数字传入社群 ID，统一转成字符串（Pydantic v2 不再隐式 int→str）。"""
        if value is None:
            return value
        return str(value).strip()


@router.post("/api/topics/clear/{group_id}")
async def clear_topic_database(group_id: str):
    """删除指定群组的话题数据库及图片缓存，活跃任务期间拒绝执行。"""
    _ensure_no_active_group_task(group_id)
    try:
        db_path = get_db_path_manager().get_topics_db_path(group_id)
        removed = await asyncio.to_thread(remove_sqlite_file, db_path)
        if removed:
            await asyncio.to_thread(_clear_group_image_cache, group_id)
        return {"message": f"群组 {group_id} 的话题数据库和图片缓存已删除" if removed else f"群组 {group_id} 的话题数据库不存在"}
    except HTTPException:
        raise
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=f"文件被占用，无法删除数据库文件: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"删除话题数据库失败: {exc}")
    finally:
        with task_state_lock:
            _group_mutations_in_progress.discard(group_id)
        bump_data_revision()


@router.get("/api/topics")
def get_topics(page: int = Query(1, ge=1, le=1_000_000), per_page: int = Query(20, ge=1, le=200), search: Optional[str] = Query(None, max_length=200)):
    """获取话题列表"""
    try:
        validate_pagination(page, per_page)
        crawler = get_crawler()

        offset = (page - 1) * per_page

        # 构建查询SQL
        if search:
            query = """
                SELECT topic_id, title, create_time, likes_count, comments_count, reading_count
                FROM topics
                WHERE title LIKE ?
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (f"%{search}%", per_page, offset)
        else:
            query = """
                SELECT topic_id, title, create_time, likes_count, comments_count, reading_count
                FROM topics
                ORDER BY create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (per_page, offset)

        crawler.db.cursor.execute(query, params)
        topics = crawler.db.cursor.fetchall()

        # 获取总数
        if search:
            crawler.db.cursor.execute("SELECT COUNT(*) FROM topics WHERE title LIKE ?", (f"%{search}%",))
        else:
            crawler.db.cursor.execute("SELECT COUNT(*) FROM topics")
        total = crawler.db.cursor.fetchone()[0]

        return {
            "topics": [
                {
                    "topic_id": str(topic[0]) if topic[0] is not None else None,
                    "title": topic[1],
                    "create_time": topic[2],
                    "likes_count": topic[3],
                    "comments_count": topic[4],
                    "reading_count": topic[5]
                }
                for topic in topics
            ],
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "pages": (total + per_page - 1) // per_page
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取话题列表失败: {str(e)}")


@router.get("/api/topics/{topic_id}/{group_id}")
def get_topic_detail(topic_id: str, group_id: str):
    """获取话题详情（仅从本地数据库读取，不主动爬取）

    注意：
    - 如果本地 topics 表中不存在该 topic_id，会返回 404；
    - 不会调用知识星球官方 API 拉取最新数据，如需补采请调用
      POST /api/topics/fetch-single/{group_id}/{topic_id}。
    """
    try:
        db = _open_local_topics_db(group_id, readonly=True)
        try:
            topic_detail = db.get_topic_detail(topic_id)
        finally:
            db.close()

        if not topic_detail:
            # 业务上这是一个"正常"的不存在场景，直接向外抛 404，
            # 避免被下面的通用异常包装成 500。
            raise HTTPException(status_code=404, detail="话题不存在")

        return topic_detail
    except HTTPException:
        # 保留原有的状态码（例如上面的 404）
        raise
    except Exception as e:
        # 只有真正的非 HTTPException 异常才包装为 500
        raise HTTPException(status_code=500, detail=f"获取话题详情失败: {str(e)}")


def _build_export_document(details: List[Dict[str, Any]], payload: "TopicsPdfExportRequest",
                           group_id: str, task_id: Optional[str] = None):
    """按请求的格式生成导出字节，返回 (bytes, 扩展名, media_type)。

    放在 PDF/docx 两条路径之间共用，避免两个入口各写一份循环与日志逻辑。
    """
    if payload.format == "docx":
        resolver = _topic_image_bytes_resolver(group_id) if payload.include_images else None
        if task_id and payload.include_images:
            add_task_log(task_id, "正在下载/读取话题图片并嵌入 Word...")
        data = build_topics_docx(
            details,
            group_id=group_id,
            include_comments=payload.include_comments,
            include_images=payload.include_images,
            image_resolver=resolver,
            page_break_between_topics=(payload.mode == "selected"),
        )
        return data, "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    data = build_topics_pdf(
        details,
        group_id=group_id,
        include_comments=payload.include_comments,
        page_break_between_topics=(payload.mode == "selected"),
    )
    return data, "pdf", "application/pdf"


def _fetch_article_markdown(article_url: str, headers: Dict[str, str], fallback_title: str) -> str:
    """抓取外部文章并转 Markdown；逐跳校验地址，绝不携带知识星球凭据。"""
    max_bytes = 5 * 1024 * 1024
    current_url = article_url
    response = None
    try:
        current_url = _validate_public_https_url(current_url)
        safe_headers = {
            "User-Agent": "Mozilla/5.0 (compatible; ZsxqCrawler/1.0)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        for _ in range(6):
            response = requests.get(
                current_url, headers=safe_headers, timeout=(10, 30),
                stream=True, allow_redirects=False,
            )
            if response.is_redirect:
                location = response.headers.get("Location", "")
                if not location:
                    raise ValueError("外部文章重定向缺少 Location")
                current_url = _validate_public_https_url(urljoin(current_url, location))
                response.close()
                response = None
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if "json" in content_type or (content_type and not any(kind in content_type for kind in ("text/html", "text/plain", "application/xhtml"))):
                return ""
            try:
                content_length = int(response.headers.get("Content-Length", "0") or 0)
            except ValueError as exc:
                raise ValueError("外部文章 Content-Length 无效") from exc
            if content_length < 0 or content_length > max_bytes:
                raise ValueError("外部文章超过 5MB 大小限制")
            raw = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if len(raw) + len(chunk) > max_bytes:
                    raise ValueError("外部文章超过 5MB 大小限制")
                raw.extend(chunk)
            encoding = response.encoding or "utf-8"
            try:
                text = bytes(raw).decode(encoding, errors="replace")
            except LookupError:
                text = bytes(raw).decode("utf-8", errors="replace")
            return article_html_to_markdown(text, fallback_title=fallback_title)
        raise ValueError("外部文章重定向次数过多")
    except Exception as exc:
        log_warning(f"Failed to export article_url as Markdown: url={article_url}, error={exc}")
        return ""
    finally:
        if response is not None:
            response.close()


@router.get("/api/topics/{topic_id}/{group_id}/export-md", dependencies=[Depends(require_export_license)])
async def export_topic_markdown(topic_id: str, group_id: str,
                                fetch_article: bool = True,
                                format: str = "zip"):
    """导出话题为 Markdown 单文件或包含资源的 ZIP 归档。

    - format=zip（默认）：返回 README.md + assets/ 目录的 zip 包，含头像与图片，离线可读
    - format=md：返回单个 .md 文件（图片用远程 URL）
    """
    try:
        crawler = get_crawler_for_group(group_id)
        topic_detail = crawler.db.get_topic_detail(topic_id)

        if not topic_detail:
            raise HTTPException(status_code=404, detail="Topic not found")

        article = ((topic_detail.get("talk") or {}).get("article") or {})
        article_url = article.get("article_url") or article.get("inline_article_url") or ""
        title = topic_detail.get("title") or article.get("title") or f"topic_{topic_id}"

        # 仅当导出格式为 md 且明确请求拉取外部文章时，才尝试外站抓取；
        # 已回写到 articles.content 的正文优先复用（平台删文后本地仍可导出），抓取成功也回写库。
        external_article_md = (article.get("content") or "").strip()
        if format == "md" and not external_article_md and fetch_article and article_url:
            external_article_md = await asyncio.to_thread(
                _fetch_article_markdown,
                article_url,
                crawler.get_stealth_headers(),
                title,
            )
            if external_article_md:
                try:
                    crawler.db.save_article_content(int(topic_id), external_article_md)
                except Exception as save_exc:
                    log_warning(f"文章正文回写数据库失败: topic={topic_id}, error={save_exc}")

        if format == "zip":
            return _download_topic_archive_response(
                topic_detail,
                f"{topic_id}_{title}",
                group_id=group_id,
                render=topic_detail_to_markdown,
                render_kwargs={"source_url": article_url or None},
            )

        # 单 .md 模式
        if external_article_md:
            markdown = external_article_md.rstrip() + (
                f"\n\n---\n\nSource: [{article.get('title') or article_url}]({article_url})\n"
            )
        else:
            markdown = topic_detail_to_markdown(topic_detail, source_url=article_url or None)

        return _download_markdown_response(markdown, f"{topic_id}_{title}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export Markdown failed: {str(e)}")


def _resolve_pdf_topic_ids(db: ZSXQDatabase, group_id: str, payload: TopicsPdfExportRequest) -> List[str]:
    if payload.mode == "selected":
        topic_ids = [str(item).strip() for item in payload.topic_ids if str(item).strip()]
        if not topic_ids:
            raise HTTPException(status_code=400, detail="请选择要打印的话题")
        return topic_ids

    joins: List[str] = []
    where = ["t.group_id = ?"]
    params: List[Any] = [group_id]

    if payload.tag_id is not None:
        joins.append("INNER JOIN topic_tags tt ON t.topic_id = tt.topic_id")
        where.append("tt.tag_id = ?")
        params.append(payload.tag_id)

    search = (payload.search or "").strip()
    if search:
        condition = db.search_condition(search, "t")
        if condition is not None:
            where.append(condition[0])
            params.extend(condition[1])
        else:
            joins.extend([
                "LEFT JOIN questions q ON t.topic_id = q.topic_id",
                "LEFT JOIN answers a ON t.topic_id = a.topic_id",
                "LEFT JOIN talks tk ON t.topic_id = tk.topic_id",
            ])
            where.append("(t.title LIKE ? OR q.text LIKE ? OR tk.text LIKE ?)")
            params.extend([f"%{search}%"] * 3)

    sql = (
        "SELECT DISTINCT t.topic_id FROM topics t "
        + " ".join(joins)
        + " WHERE " + " AND ".join(where)
        + " ORDER BY t.create_time DESC"
    )
    if payload.mode == "first":
        sql += " LIMIT ?"
        params.append(payload.count or 20)

    return [str(row[0]) for row in db.conn.execute(sql, params).fetchall()]


class TopicsTableExportRequest(BaseModel):
    """表格（CSV）导出请求：范围口径与 PDF/Word 完全一致，只是不再产出文档。"""

    group_id: str = Field(..., description="群组ID")
    mode: Literal["selected", "first", "all"] = Field(default="all", description="导出范围")
    topic_ids: List[str] = Field(default_factory=list, max_length=5000, description="选中话题ID列表")
    count: Optional[int] = Field(default=None, ge=1, le=5000, description="最新前N个话题")
    search: Optional[str] = Field(default=None, description="按当前搜索词筛选")
    tag_id: Optional[int] = Field(default=None, description="按当前标签筛选")

    @field_validator("group_id", mode="before")
    @classmethod
    def _normalize_group_id(cls, value: Any) -> Any:
        if value is None:
            return value
        return str(value).strip()


CSV_HEADERS = [
    "话题ID", "类型", "标题", "作者ID", "创建时间", "精华", "置顶",
    "点赞", "评论", "阅读", "浏览人数", "赞赏", "标签", "正文摘要",
]

# 正文摘要长度：够在表格里看出主题，又不至于把单元格撑到几万字符
_CSV_SUMMARY_CHARS = 200

# 一次按 topic_id 批量取行；标签与正文用关联子查询，避免 N+1 次往返
_CSV_SELECT = """
SELECT
    t.topic_id, t.type, t.title, t.create_time, t.digested, t.sticky,
    t.likes_count, t.comments_count, t.reading_count, t.readers_count, t.rewards_count,
    (SELECT owner_user_id FROM talks WHERE topic_id = t.topic_id LIMIT 1),
    (SELECT group_concat(tg.tag_name, ' ') FROM topic_tags tt
        JOIN tags tg ON tg.tag_id = tt.tag_id WHERE tt.topic_id = t.topic_id),
    (SELECT group_concat(text, ' ') FROM talks WHERE topic_id = t.topic_id),
    (SELECT group_concat(text, ' ') FROM questions WHERE topic_id = t.topic_id),
    (SELECT group_concat(text, ' ') FROM answers WHERE topic_id = t.topic_id)
FROM topics t
WHERE t.topic_id IN ({placeholders})
"""


def _csv_summary(*parts: Optional[str]) -> str:
    """把正文/问答/回答合成单行摘要：去掉换行与多余空格，截断到固定长度。"""
    text = " ".join(part for part in parts if part)
    return re.sub(r"\s+", " ", text).strip()[:_CSV_SUMMARY_CHARS]


def _csv_inline(value: Optional[str], limit: int = 500) -> str:
    """把可能带换行的单元格压成单行，避免 Excel 里行高被撑开。"""
    return re.sub(r"\s+", " ", value or "").strip()[:limit]


@router.post("/api/topics/export-csv", dependencies=[Depends(require_export_license)])
def export_topics_csv(payload: TopicsTableExportRequest):
    """把话题导出为 CSV（UTF-8 BOM，Excel 双击不乱码），供筛选、透视与统计。

    为什么不用 xlsx：`pyproject.toml` 没有 openpyxl，新增依赖会连带改离线 wheelhouse
    与 PyInstaller hooks；CSV 零依赖，Excel/WPS/Numbers 都能直接打开。
    """
    group_id = str(payload.group_id).strip()
    db = _open_local_topics_db(group_id)
    rows: Dict[str, Any] = {}
    topic_ids: List[str] = []
    try:
        resolve_payload = TopicsPdfExportRequest(
            group_id=group_id,
            mode=payload.mode,
            topic_ids=payload.topic_ids,
            count=payload.count,
            search=payload.search,
            tag_id=payload.tag_id,
        )
        topic_ids = _resolve_pdf_topic_ids(db, group_id, resolve_payload)
        for start in range(0, len(topic_ids), 500):
            chunk = topic_ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            cursor = db.conn.execute(_CSV_SELECT.format(placeholders=placeholders), chunk)
            for record in cursor.fetchall():
                rows[str(record[0])] = record
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取话题失败: {exc}")
    finally:
        db.close()

    if not rows:
        raise HTTPException(status_code=404, detail="未找到可导出的话题")

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_HEADERS)
    exported = 0
    for topic_id in topic_ids:
        record = rows.get(topic_id)
        if not record:
            continue
        exported += 1
        writer.writerow([
            record[0],
            record[1] or "",
            _csv_inline(record[2]),
            record[11] or "",
            record[3] or "",
            "是" if record[4] else "否",
            "是" if record[5] else "否",
            record[6] or 0,
            record[7] or 0,
            record[8] or 0,
            record[9] or 0,
            record[10] or 0,
            record[12] or "",
            _csv_summary(record[13], record[14], record[15]),
        ])

    # BOM 让 Excel 认出 UTF-8，否则中文在 Windows 版 Excel 会变成乱码
    data = ("\ufeff" + buffer.getvalue()).encode("utf-8")
    filename = (
        f"zsxq_topics_{safe_filename(group_id)}_"
        f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )
    log_info(f"CSV export: group={group_id}, rows={exported}, bytes={len(data)}")
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/topics/export-pdf", dependencies=[Depends(require_export_license)])
async def export_topics_pdf(payload: TopicsPdfExportRequest):
    """将选中、最新前N个或全部话题及其回答/评论导出为 PDF 或 Word。"""
    group_id = str(payload.group_id).strip()
    db = _open_local_topics_db(group_id)
    details: List[Dict[str, Any]] = []
    seen = set()
    missing = []

    try:
        topic_ids = _resolve_pdf_topic_ids(db, group_id, payload)
        for topic_id in topic_ids:
            if topic_id in seen:
                continue
            seen.add(topic_id)
            detail = db.get_topic_detail(topic_id)
            if detail:
                details.append(detail)
            else:
                missing.append(topic_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取话题详情失败: {str(e)}")
    finally:
        db.close()

    if missing:
        log_warning(f"PDF/Word export skipped missing topics: group={group_id}, count={len(missing)}")

    if not details:
        raise HTTPException(status_code=404, detail="未找到可导出的话题")

    data, extension, media_type = await asyncio.to_thread(
        _build_export_document, details, payload, group_id,
    )
    filename = (
        f"zsxq_topics_{safe_filename(group_id)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{extension}"
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


def run_pdf_export_task(task_id: str, payload_data: Dict[str, Any]) -> None:
    payload = TopicsPdfExportRequest(**payload_data)
    group_id = str(payload.group_id).strip()
    db = _open_local_topics_db(group_id)
    details: List[Dict[str, Any]] = []

    try:
        update_task(task_id, "running", "正在解析打印范围...")
        topic_ids = _resolve_pdf_topic_ids(db, group_id, payload)
        total = len(topic_ids)
        add_task_log(task_id, f"打印范围确定：{total} 个话题，包含评论={'是' if payload.include_comments else '否'}")
        if total == 0:
            raise RuntimeError("未找到可导出的话题")

        seen = set()
        for index, topic_id in enumerate(topic_ids, start=1):
            if is_task_stopped(task_id):
                return
            if topic_id in seen:
                continue
            seen.add(topic_id)
            detail = db.get_topic_detail(topic_id)
            if detail:
                details.append(detail)
            if index % 100 == 0 or index == total:
                add_task_log(task_id, f"读取话题详情：{index}/{total}")

        if not details:
            raise RuntimeError("未找到可导出的话题详情")
        if is_task_stopped(task_id):
            return

        update_task(task_id, "running", f"正在生成文档（{len(details)} 个话题）...")
        data, extension, _media_type = _build_export_document(
            details, payload, group_id, task_id=task_id,
        )

        export_dir = os.path.join(_get_output_dir(), "exports")
        os.makedirs(export_dir, exist_ok=True)
        filename = (
            f"zsxq_topics_{safe_filename(group_id)}_"
            f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.{extension}"
        )
        export_path = os.path.join(export_dir, filename)
        with open(export_path, "wb") as f:
            f.write(data)

        label = "Word" if extension == "docx" else "PDF"
        update_task(
            task_id,
            "completed",
            f"{label} 已生成：{len(details)} 个话题",
            {
                # 保留 pdf_path 键名以兼容旧前端与既有下载端点
                "pdf_path": export_path,
                "filename": filename,
                "format": extension,
                "topics_count": len(details),
                "size_bytes": len(data),
            },
        )
    except HTTPException as exc:
        update_task(task_id, "failed", str(exc.detail))
    except Exception as exc:
        add_task_log(task_id, f"生成文档失败：{exc}")
        update_task(task_id, "failed", f"生成文档失败：{exc}")
    finally:
        db.close()


@router.post("/api/topics/export-pdf-task", dependencies=[Depends(require_export_license)])
def create_topics_pdf_task(payload: TopicsPdfExportRequest):
    """创建大范围 PDF/Word 导出后台任务，避免前端请求等待超时。"""
    label = "Word" if payload.format == "docx" else "PDF"
    scope = {
        "selected": f"导出选中话题（{len(payload.topic_ids)} 个）",
        "first": f"导出最新 {payload.count or 20} 个话题",
        "all": "导出全部话题",
    }.get(payload.mode, "导出话题")
    description = f"{label} {scope}"
    task_id = create_task("pdf_export", description, str(payload.group_id),
                              params=payload.model_dump())
    _spawn_task_worker(task_id, run_pdf_export_task, task_id, payload.model_dump())
    return {"task_id": task_id, "message": f"{label} 导出任务已创建", "success": True}


@router.get("/api/pdf-exports/{task_id}/download", dependencies=[Depends(require_export_license)])
def download_topics_pdf(task_id: str):
    task = current_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="文档导出任务不存在")
    if task.get("status") != "completed":
        raise HTTPException(status_code=409, detail="文档尚未生成完成")

    result = task.get("result") or {}
    export_path = str(result.get("pdf_path") or "")
    filename = str(result.get("filename") or "topics.pdf")
    if not export_path or not os.path.isfile(export_path):
        raise HTTPException(status_code=404, detail="导出文件不存在或已被清理")

    if filename.lower().endswith(".docx"):
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        media_type = "application/pdf"

    return FileResponse(
        export_path,
        media_type=media_type,
        filename=filename,
        headers={"Cache-Control": "no-store"},
    )


def _persist_partial_comments_and_pending(
    db: Any, tid_int: int, comments: List[Dict[str, Any]], target_count: int
) -> tuple:
    """限流中断时先保存已抓评论并记录待办，返回 (已保存条数, 待办是否写入成功)。

    用 SAVEPOINT 包裹失败回滚，避免误伤连接上其它未提交事务；若部分评论写入失败，
    再单独尝试写待办，且返回真实保存数量，不能虚报。
    """
    saved = 0
    savepoint_started = False
    try:
        if hasattr(db, "cursor"):
            db.cursor.execute("SAVEPOINT topic_comments_partial")
            savepoint_started = True
        if comments:
            db.import_additional_comments(tid_int, comments)
            saved = len(comments)
        db.mark_comment_fetch_pending(tid_int, target_count)
        if savepoint_started:
            db.cursor.execute("RELEASE SAVEPOINT topic_comments_partial")
            savepoint_started = False
        db.conn.commit()
        return saved, True
    except Exception as exc:
        log_warning(f"保存限流前已抓评论失败: topic={tid_int}, error={exc}")
        if savepoint_started:
            try:
                db.cursor.execute("ROLLBACK TO SAVEPOINT topic_comments_partial")
                db.cursor.execute("RELEASE SAVEPOINT topic_comments_partial")
            except Exception:
                pass
        try:
            db.mark_comment_fetch_pending(tid_int, target_count)
            db.conn.commit()
            return 0, True
        except Exception as pending_exc:
            try:
                db.conn.rollback()
            except Exception:
                pass
            log_warning(f"评论待办写入失败: topic={tid_int}, error={pending_exc}")
            return 0, False


def _persist_rate_limited_comments(
    db: Any, tid_int: int, target_count: int, exc: Exception
) -> tuple:
    partial_comments = list(getattr(exc, "partial_comments", []) or [])
    saved, pending_saved = _persist_partial_comments_and_pending(
        db, tid_int, partial_comments, target_count
    )
    return partial_comments, saved, pending_saved


def _partial_comment_rate_limit_note(
    partial_comments: List[Dict[str, Any]], saved: int, pending_saved: bool, remaining: int
) -> str:
    parts: List[str] = []
    if partial_comments:
        if saved:
            parts.append(f"已先保存 {saved} 条")
        else:
            parts.append(f"已获取 {len(partial_comments)} 条但落库失败")
    parts.append("已记待办" if pending_saved else "待办写入失败")
    parts.append(f"请约 {remaining} 秒后重试")
    return "，".join(parts)


@router.post("/api/topics/{topic_id}/{group_id}/refresh")
async def refresh_topic(topic_id: str, group_id: str):
    """实时更新单个话题信息"""
    try:
        crawler = get_crawler_for_group(group_id)

        # 使用知识星球API获取最新话题信息
        url = f"https://api.zsxq.com/v2/topics/{topic_id}/info"
        headers = crawler.get_stealth_headers()

        response = await async_requests_get(url, headers=headers, timeout=30)

        if response.status_code == 200:
            data = response.json()
            if data.get('succeeded') and data.get('resp_data'):
                rate_limit_guard.mark_success()
                topic_data = data['resp_data']['topic']

                # 完整导入抓到的详情：旧版只更新统计字段，正文/图片/标签的变化会被丢弃
                if not crawler.db.import_topic_data(topic_data, atomic=True):
                    return {"success": False, "message": "话题写入数据库失败（已回滚）"}
                crawler.db.conn.commit()

                comments_complete = True
                comments_rate_limited = False
                comments_fetched = 0
                comments_rate_limit_note = ""
                if topic_data.get('comments_count', 0) > 8:
                    tid_int = int(topic_id)
                    comments_target = topic_data.get('comments_count', 0) or 0
                    try:
                        additional_comments, complete = crawler.fetch_all_comments_with_status(
                            tid_int, comments_target, via_user=True
                        )
                        if additional_comments:
                            crawler.db.import_additional_comments(tid_int, additional_comments)
                            comments_fetched = len(additional_comments)
                        if complete:
                            crawler.db.clear_comment_fetch_pending(tid_int)
                        else:
                            comments_complete = False
                            crawler.db.mark_comment_fetch_pending(
                                tid_int, comments_target
                            )
                        crawler.db.conn.commit()
                    except rate_limit_guard.RateLimitExceeded as e:
                        comments_complete = False
                        comments_rate_limited = True
                        partial_comments, saved, pending_saved = _persist_rate_limited_comments(
                            crawler.db, tid_int, comments_target, e
                        )
                        comments_fetched = saved
                        remaining = max(1, math.ceil(float(e.remaining_seconds or 0)))
                        comments_rate_limit_note = _partial_comment_rate_limit_note(
                            partial_comments, saved, pending_saved, remaining
                        )
                        log_warning(
                            f"刷新话题时补抓评论触发平台限流: {e}（{comments_rate_limit_note}）"
                        )
                    except Exception as e:
                        # 评论失败不影响已入库的话题，但必须留下待办并如实告知
                        comments_complete = False
                        try:
                            crawler.db.mark_comment_fetch_pending(
                                tid_int, comments_target
                            )
                            crawler.db.conn.commit()
                        except Exception:
                            pass
                        log_warning(f"刷新话题时补抓评论失败: {e}")

                return {
                    "success": True,
                    "message": (
                        f"话题信息已更新（评论抓取触发平台限流，{comments_rate_limit_note}）"
                        if comments_rate_limited else "话题信息已更新"
                    ),
                    "comments_complete": comments_complete,
                    "comments_rate_limited": comments_rate_limited,
                    "comments_fetched": comments_fetched,
                    "updated_data": {
                        "likes_count": topic_data.get('likes_count', 0),
                        "comments_count": topic_data.get('comments_count', 0),
                        "reading_count": topic_data.get('reading_count', 0),
                        "readers_count": topic_data.get('readers_count', 0)
                    }
                }
            else:
                if normalize_error_code(data.get('code')) == 1059:
                    _note_rate_limit("topic_refresh")
                    return {"success": False, "message": "平台限流（1059），请稍后重试"}
                return {"success": False, "message": "API返回数据格式错误"}
        else:
            return {"success": False, "message": f"API请求失败: {response.status_code}"}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新话题失败: {str(e)}")


@router.post("/api/topics/{topic_id}/{group_id}/fetch-comments")
def fetch_more_comments(topic_id: str, group_id: str):
    """手动获取话题的更多评论（在已存在本地话题记录的前提下）"""
    try:
        crawler = get_crawler_for_group(group_id)

        # 先获取话题基本信息（仅查本地）
        topic_detail = crawler.db.get_topic_detail(topic_id)
        if not topic_detail:
            # 同样这属于业务层面的"话题未采集"，直接返回 404
            raise HTTPException(status_code=404, detail="话题不存在")

        comments_count = topic_detail.get('comments_count', 0)
        if comments_count <= 8:
            return {
                "success": True,
                "message": f"话题只有 {comments_count} 条评论，无需获取更多",
                "comments_fetched": 0
            }

        # 获取更多评论
        tid_int = int(topic_id)
        try:
            additional_comments, complete = crawler.fetch_all_comments_with_status(
                tid_int, comments_count, via_user=True
            )
            if additional_comments:
                crawler.db.import_additional_comments(tid_int, additional_comments)
            if complete:
                crawler.db.clear_comment_fetch_pending(tid_int)
                crawler.db.conn.commit()
                message = (
                    f"成功获取并导入 {len(additional_comments)} 条评论"
                    if additional_comments else "没有更多评论"
                )
                return {
                    "success": True,
                    "message": message,
                    "comments_fetched": len(additional_comments),
                    "complete": True
                }
            crawler.db.mark_comment_fetch_pending(tid_int, comments_count)
            crawler.db.conn.commit()
            return {
                "success": False,
                "message": (
                    f"评论未抓全（已获取 {len(additional_comments)} 条），已记待办，"
                    f"稍后重试将继续补采"
                ),
                "comments_fetched": len(additional_comments),
                "complete": False
            }
        except rate_limit_guard.RateLimitExceeded as e:
            partial_comments, saved, pending_saved = _persist_rate_limited_comments(
                crawler.db, tid_int, comments_count, e
            )
            remaining = max(1, math.ceil(float(e.remaining_seconds or 0)))
            if partial_comments:
                saved_note = (
                    f"已先保存 {saved} 条（共获取 {len(partial_comments)} 条）"
                    if saved else f"已获取 {len(partial_comments)} 条但落库失败"
                )
            else:
                saved_note = "评论未抓全"
            pending_note = "已记待办" if pending_saved else "待办写入失败"
            return {
                "success": False,
                "rate_limited": True,
                "message": (
                    f"平台限流（1059），{saved_note}，{pending_note}，"
                    f"请约 {remaining} 秒后重试"
                ),
                "comments_fetched": saved,
                "complete": False
            }
        except Exception as e:
            # 抓取/写库异常也记待办：否则评论数已与平台一致时，自动同步不会再触发补采
            try:
                crawler.db.mark_comment_fetch_pending(tid_int, comments_count)
                crawler.db.conn.commit()
            except Exception:
                pass
            return {
                "success": False,
                "message": f"获取评论时出错: {str(e)}（已记待办，稍后自动重试）",
                "comments_fetched": 0,
                "complete": False
            }

    except HTTPException:
        # 保留显式抛出的业务错误（例如 404）
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取更多评论失败: {str(e)}")


@router.delete("/api/topics/{topic_id}/{group_id}")
def delete_single_topic(topic_id: str, group_id: str):
    """删除单个话题及其所有关联数据"""
    crawler = None
    try:
        # 使用指定群组的爬虫实例，以便复用其数据库连接
        crawler = get_crawler_for_group(str(group_id))

        # 检查话题是否存在且属于该群组
        crawler.db.cursor.execute('SELECT COUNT(*) FROM topics WHERE topic_id = ? AND group_id = ?', (topic_id, group_id))
        exists = crawler.db.cursor.fetchone()[0] > 0
        if not exists:
            return {"success": False, "message": "话题不存在"}

        # 依赖顺序删除关联数据
        tables_to_clean = [
            'user_liked_emojis',
            'like_emojis',
            'likes',
            'images',
            'comments',
            'answers',
            'questions',
            'articles',
            'talks',
            'topic_files',
            'topic_tags',
            'topic_favorites',
            'comment_fetch_pending'
        ]

        for table in tables_to_clean:
            crawler.db.cursor.execute(f'DELETE FROM {table} WHERE topic_id = ?', (topic_id,))

        # 最后删除话题本身（限定群组）
        crawler.db.cursor.execute('DELETE FROM topics WHERE topic_id = ? AND group_id = ?', (topic_id, group_id))
        topic_search.remove_topic(crawler.db.conn, topic_id)

        deleted = crawler.db.cursor.rowcount
        crawler.db.conn.commit()
        if deleted > 0:
            bump_data_revision()

        return {"success": True, "deleted_topic_id": str(topic_id), "deleted": deleted > 0}
    except Exception as e:
        try:
            if crawler and hasattr(crawler, 'db') and crawler.db:
                crawler.db.conn.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"删除话题失败: {str(e)}")


@router.post("/api/topics/fetch-single/{group_id}/{topic_id}")
async def fetch_single_topic(group_id: str, topic_id: str, fetch_comments: bool = True):
    """爬取并导入单个话题（用于特殊话题测试），可选拉取完整评论"""
    try:
        # 使用该群的自动匹配账号
        crawler = get_crawler_for_group(str(group_id))

        # 拉取话题详细信息
        url = f"https://api.zsxq.com/v2/topics/{topic_id}/info"
        headers = crawler.get_stealth_headers()
        response = await async_requests_get(url, headers=headers, timeout=30)

        if response.status_code != 200:
            raise HTTPException(status_code=response.status_code, detail="API请求失败")

        data = response.json()
        if not data.get("succeeded") or not data.get("resp_data"):
            if normalize_error_code(data.get("code")) == 1059:
                _note_rate_limit("topic_fetch_single")
                raise HTTPException(status_code=429, detail="平台限流（1059），请稍后重试")
            raise HTTPException(status_code=400, detail="API返回失败")
        rate_limit_guard.mark_success()

        topic = (data.get("resp_data", {}) or {}).get("topic", {}) or {}

        if not topic:
            raise HTTPException(status_code=404, detail="未获取到有效话题数据")

        # 校验话题所属群组一致性
        topic_group_id = str((topic.get("group") or {}).get("group_id", ""))
        if topic_group_id and topic_group_id != str(group_id):
            raise HTTPException(status_code=400, detail="该话题不属于当前群组")

        # 判断话题是否已存在
        crawler.db.cursor.execute('SELECT topic_id FROM topics WHERE topic_id = ?', (topic_id,))
        existed = crawler.db.cursor.fetchone() is not None

        # 导入话题完整数据（原子写入；失败必须回滚并报错，不能把失败当成功返回）
        if not crawler.db.import_topic_data(topic, atomic=True):
            try:
                crawler.db.conn.rollback()
            except Exception:
                pass
            raise HTTPException(status_code=500, detail="话题写入数据库失败（已回滚）")
        crawler.db.conn.commit()

        # 可选：获取完整评论
        comments_fetched = 0
        comments_complete = True
        comments_rate_limited = False
        comments_rate_limit_note = ""
        tid_int = int(topic_id)
        if fetch_comments:
            comments_count = topic.get("comments_count", 0) or 0
            if comments_count > 0:
                try:
                    additional_comments, complete = crawler.fetch_all_comments_with_status(
                        tid_int, comments_count, via_user=True
                    )
                    if additional_comments:
                        crawler.db.import_additional_comments(tid_int, additional_comments)
                        comments_fetched = len(additional_comments)
                    comments_complete = complete
                    if complete:
                        crawler.db.clear_comment_fetch_pending(tid_int)
                    else:
                        crawler.db.mark_comment_fetch_pending(tid_int, comments_count)
                    crawler.db.conn.commit()
                except rate_limit_guard.RateLimitExceeded as e:
                    comments_complete = False
                    comments_rate_limited = True
                    partial_comments, saved, pending_saved = _persist_rate_limited_comments(
                        crawler.db, tid_int, comments_count, e
                    )
                    comments_fetched = saved
                    remaining = max(1, math.ceil(float(e.remaining_seconds or 0)))
                    comments_rate_limit_note = _partial_comment_rate_limit_note(
                        partial_comments, saved, pending_saved, remaining
                    )
                    log_warning(f"单话题评论获取触发平台限流: {e}（{comments_rate_limit_note}）")
                except Exception as e:
                    # 评论失败不影响已入库的话题，但必须留下待办并如实告知
                    comments_complete = False
                    try:
                        crawler.db.mark_comment_fetch_pending(tid_int, comments_count)
                        crawler.db.conn.commit()
                    except Exception:
                        pass
                    print(f"⚠️ 单话题评论获取失败: {e}")

        return {
            "success": True,
            "topic_id": str(topic_id),
            "group_id": int(group_id),
            "imported": "updated" if existed else "created",
            "comments_fetched": comments_fetched,
            "comments_complete": comments_complete,
            "comments_rate_limited": comments_rate_limited,
            "message": (
                f"评论抓取触发平台限流，{comments_rate_limit_note}"
                if comments_rate_limited else ""
            ),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"单个话题采集失败: {str(e)}")


@router.get("/api/groups/{group_id}/tags")
def get_group_tags(group_id: str):
    """获取指定群组的所有标签"""
    try:
        db = _open_local_topics_db(group_id)
        try:
            tags = db.get_tags_by_group(int(group_id))
        finally:
            db.close()
        
        return {
            "tags": tags,
            "total": len(tags)
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取标签列表失败: {str(e)}")


@router.get("/api/groups/{group_id}/tags/{tag_id}/topics")
def get_topics_by_tag(group_id: int, tag_id: int, page: int = 1, per_page: int = 20):
    """根据标签获取指定群组的话题列表"""
    try:
        db = _open_local_topics_db(str(group_id))
        try:
            db.cursor.execute('SELECT COUNT(*) FROM tags WHERE tag_id = ? AND group_id = ?', (tag_id, group_id))
            tag_count = db.cursor.fetchone()[0]
            
            if tag_count == 0:
                raise HTTPException(status_code=404, detail="标签在该群组中不存在")

            result = db.get_topics_by_tag(tag_id, page, per_page)
        finally:
            db.close()
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"根据标签获取话题失败: {str(e)}")


@router.get("/api/groups/{group_id}/topics")
def get_group_topics(group_id: int, page: int = 1, per_page: int = 20, search: Optional[str] = None):
    """获取指定群组的话题列表"""
    db = None
    try:
        db = _open_local_topics_db(str(group_id), readonly=True)
        cursor = db.cursor

        # 🧪 调试：打印当前使用的数据库路径
        try:
            db_path = getattr(db, "db_path", None)
            print(f"[DEBUG get_group_topics] group_id={group_id}, db_path={db_path}, page={page}, per_page={per_page}")
        except Exception as e:
            print(f"[DEBUG get_group_topics] failed to print db_path: {e}")

        offset = (page - 1) * per_page

        # 搜索优先走 FTS5 索引（中文双字），索引缺失或单字查询时退回 LIKE
        search_condition = db.search_condition(search, "t") if search else None
        if search_condition is not None:
            search_sql, search_params = search_condition
        else:
            search_sql = "(t.title LIKE ? OR q.text LIKE ? OR tk.text LIKE ?)"
            search_params = [f"%{search}%"] * 3 if search else []

        # 构建查询SQL - 包含所有内容类型
        if search:
            query = """
                SELECT
                    t.topic_id, t.title, t.create_time, t.likes_count, t.comments_count,
                    t.reading_count, t.type, t.digested, t.sticky,
                    q.text as question_text,
                    a.text as answer_text,
                    tk.text as talk_text,
                    u.user_id, u.name, u.avatar_url, t.imported_at
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                LEFT JOIN users u ON tk.owner_user_id = u.user_id
                WHERE t.group_id = ? AND """ + search_sql + """
                ORDER BY t.create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (group_id, *search_params, per_page, offset)
        else:
            query = """
                SELECT
                    t.topic_id, t.title, t.create_time, t.likes_count, t.comments_count,
                    t.reading_count, t.type, t.digested, t.sticky,
                    q.text as question_text,
                    a.text as answer_text,
                    tk.text as talk_text,
                    u.user_id, u.name, u.avatar_url, t.imported_at
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                LEFT JOIN users u ON tk.owner_user_id = u.user_id
                WHERE t.group_id = ?
                ORDER BY t.create_time DESC
                LIMIT ? OFFSET ?
            """
            params = (group_id, per_page, offset)

        cursor.execute(query, params)
        topics = cursor.fetchall()

        # 🧪 调试：打印前若干条话题的 topic_id 和标题
        try:
            debug_rows = topics[:10]
            debug_list = [(row[0], row[1]) for row in debug_rows]
            print(f"[DEBUG get_group_topics] first topics from DB (topic_id, title): {debug_list}")

            # 特别打印"Offer选择"这条（如果存在）
            for row in debug_rows:
                title = row[1] or ""
                if isinstance(title, str) and title.startswith("Offer选择"):
                    print(f"[DEBUG get_group_topics] Offer topic row from DB: topic_id={row[0]}, title={title}")
        except Exception as e:
            print(f"[DEBUG get_group_topics] failed to debug topics: {e}")

        # 获取总数（与列表查询使用相同的 JOIN 和过滤条件，避免页码/总数不一致）
        if search:
            cursor.execute("""
                SELECT COUNT(*)
                FROM topics t
                LEFT JOIN questions q ON t.topic_id = q.topic_id
                LEFT JOIN answers a ON t.topic_id = a.topic_id
                LEFT JOIN talks tk ON t.topic_id = tk.topic_id
                WHERE t.group_id = ? AND """ + search_sql + """
            """, (group_id, *search_params))
        else:
            cursor.execute("SELECT COUNT(*) FROM topics WHERE group_id = ?", (group_id,))
        total = cursor.fetchone()[0]

        # 处理话题数据
        topics_list = []
        image_status_map = {}
        if image_blob_module.has_table(db.conn, "images"):
            image_status_map = image_blob_module.get_topic_image_status_map(
                db.conn, [int(row[0]) for row in topics if row[0] is not None]
            )
        # 话题图片任务状态的真值在 topic_image_state（与 image_routes 同一份 dict），
        # 这里只取本群的活动任务；读状态不必依赖整个图片域。
        active_topic_jobs = active_topic_image_jobs(group_id)
        for topic in topics:
            # 注意：topic_id 可能超过 JavaScript 的安全整数范围（2^53-1），
            # 如果以数字形式传递到前端会发生精度丢失（例如 82811852151825212 变成 82811852151825220）。
            # 因此这里统一将 topic_id 序列化为字符串，前端也应按字符串处理。
            topic_data = {
                "topic_id": str(topic[0]) if topic[0] is not None else None,
                "title": topic[1],
                "create_time": topic[2],
                "likes_count": topic[3],
                "comments_count": topic[4],
                "reading_count": topic[5],
                "type": topic[6],
                "digested": bool(topic[7]) if topic[7] is not None else False,
                "sticky": bool(topic[8]) if topic[8] is not None else False,
                "imported_at": topic[15] if len(topic) > 15 else None  # 获取时间
            }
            image_counts = image_status_map.get(int(topic[0]), {"total": 0, "local": 0, "network": 0})
            saving = int(topic[0]) in active_topic_jobs
            topic_data.update({
                "image_total": image_counts["total"],
                "image_local_count": image_counts["local"],
                "image_network_count": image_counts["network"],
                "image_save_enabled": bool(image_counts["local"] or saving),
                "image_save_partial": bool(image_counts["local"] and image_counts["network"]),
                "image_save_saving": saving,
                "image_save_task_id": active_topic_jobs.get(int(topic[0])),
            })

            # 添加内容文本
            if topic[6] == 'q&a':
                # 问答类型话题
                topic_data['question_text'] = topic[9] if topic[9] else ''
                topic_data['answer_text'] = topic[10] if topic[10] else ''
            else:
                # 其他类型话题（talk、article等）
                topic_data['talk_text'] = topic[11] if topic[11] else ''
                if topic[12]:  # 有作者信息
                    topic_data['author'] = {
                        'user_id': topic[12],
                        'name': topic[13],
                        'avatar_url': topic[14]
                    }

            topics_list.append(topic_data)

        # 标记收藏状态（本地 ∪ 平台收藏合集）
        try:
            local_favorite_ids = db.get_local_favorite_ids()
            platform_favorite_ids = db.get_platform_favorite_ids()
        except Exception:
            local_favorite_ids = set()
            platform_favorite_ids = set()
        for item in topics_list:
            try:
                topic_id_int = int(item['topic_id'])
            except (TypeError, ValueError):
                topic_id_int = None
            is_local = topic_id_int in local_favorite_ids
            is_platform = topic_id_int in platform_favorite_ids
            item['is_local_favorite'] = is_local
            item['is_platform_favorite'] = is_platform
            item['favorite_source'] = (
                'local+platform' if (is_local and is_platform)
                else 'platform' if is_platform
                else 'local' if is_local
                else None
            )

        return {
            "topics": topics_list,
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "pages": (total + per_page - 1) // per_page
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取群组话题失败: {str(e)}")
    finally:
        if db:
            db.close()


@router.delete("/api/groups/{group_id}/topics")
def delete_group_topics(group_id: int):
    """删除指定群组的所有话题数据"""
    crawler = None
    try:
        # 使用指定群组的爬虫实例
        crawler = get_crawler_for_group(str(group_id))

        # 获取删除前的统计信息
        crawler.db.cursor.execute('SELECT COUNT(*) FROM topics WHERE group_id = ?', (group_id,))
        topics_count = crawler.db.cursor.fetchone()[0]

        if topics_count == 0:
            return {
                "message": "该群组没有话题数据",
                "deleted_count": 0
            }

        # 删除相关数据（按照外键依赖顺序）
        tables_to_clean = [
            ('user_liked_emojis', 'topic_id'),
            ('like_emojis', 'topic_id'),
            ('likes', 'topic_id'),
            ('images', 'topic_id'),
            ('comments', 'topic_id'),
            ('answers', 'topic_id'),
            ('questions', 'topic_id'),
            ('articles', 'topic_id'),
            ('talks', 'topic_id'),
            ('topic_files', 'topic_id'),  # 添加话题文件表
            ('topic_tags', 'topic_id'),   # 添加话题标签关联表
            ('topics', 'group_id')
        ]

        deleted_counts = {}

        for table, id_column in tables_to_clean:
            if id_column == 'group_id':
                # 直接按group_id删除
                crawler.db.cursor.execute(f'DELETE FROM {table} WHERE {id_column} = ?', (group_id,))
            else:
                # 按topic_id删除，需要先找到该群组的所有topic_id
                crawler.db.cursor.execute(f'''
                    DELETE FROM {table}
                    WHERE {id_column} IN (
                        SELECT topic_id FROM topics WHERE group_id = ?
                    )
                ''', (group_id,))

            deleted_counts[table] = crawler.db.cursor.rowcount

        # 提交事务
        crawler.db.conn.commit()

        return {
            "message": f"成功删除群组 {group_id} 的所有话题数据",
            "deleted_topics_count": topics_count,
            "deleted_details": deleted_counts
        }

    except Exception as e:
        # 回滚事务（crawler 初始化失败时不能访问其数据库）
        if crawler is not None and getattr(crawler, "db", None):
            try:
                crawler.db.conn.rollback()
            except Exception:
                pass
        raise HTTPException(status_code=500, detail=f"删除话题数据失败: {str(e)}")


# ---------------------------------------------------------------- 全文检索索引


SEARCH_INDEX_TASK_TYPE = "rebuild_search_index"


def _search_index_status(group_id: str) -> Dict[str, Any]:
    """读取某群索引状态；库不存在时返回 exists=False，不抛 404（页面要能显示「未建索引」）。"""
    db_path = get_db_path_manager().get_topics_db_path(str(group_id))
    if not os.path.exists(db_path):
        return {"exists": False, "topics": 0, "indexed": 0, "ready": False}
    db = ZSXQDatabase(db_path, readonly=True)
    try:
        topics = int(db.conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0])
        indexed = topic_search.count_rows(db.conn)
    finally:
        db.close()
    return {
        "exists": True,
        "topics": topics,
        "indexed": indexed,
        "ready": topics > 0 and indexed >= topics,
    }


def run_search_index_rebuild(task_id: str, group_id: str) -> None:
    """后台重建该群索引：分批提交、可停止，进度写任务日志。"""
    try:
        update_task(task_id, status="running", message="重建全文索引")
        add_task_log(
            task_id,
            "开始重建全文索引（FTS5，中文双字切分）。期间该群其它写任务会被互斥挡住。",
            group_id,
        )
        db_path = get_db_path_manager().get_topics_db_path(str(group_id))
        db = ZSXQDatabase(db_path)

        def on_progress(indexed: int, total: int) -> None:
            if indexed % 500 == 0 or indexed == total:
                add_task_log(task_id, f"已索引 {indexed}/{total}", group_id)

        try:
            result = topic_search.rebuild(
                db.conn,
                batch_size=200,
                on_progress=on_progress,
                should_stop=lambda: is_task_stopped(task_id),
            )
        finally:
            db.close()

        if is_task_stopped(task_id):
            update_task(task_id, status="cancelled", message="索引重建已停止，已完成部分仍然可用")
            return
        if not result.get("ok"):
            update_task(task_id, status="failed", message="当前 SQLite 不支持 FTS5，搜索将继续使用 LIKE")
            return
        update_task(
            task_id,
            status="completed",
            message=f"索引重建完成：{result['indexed']}/{result['total']} 条",
            result={"indexed": result["indexed"], "total": result["total"]},
        )
    except Exception as exc:  # noqa: BLE001 - 任务线程必须把失败落成任务状态
        log_warning(f"重建搜索索引失败：{exc}")
        update_task(task_id, status="failed", message=f"索引重建失败：{exc}")


@router.post("/api/groups/{group_id}/search-index/rebuild")
def rebuild_search_index(group_id: str):
    """为指定群重建全文索引（老库补索引 / 索引损坏后重来）。"""
    try:
        task_id = create_task(
            SEARCH_INDEX_TASK_TYPE,
            f"重建搜索索引 (群组: {group_id})",
            group_id,
        )
        _spawn_task_worker(task_id, run_search_index_rebuild, task_id, str(group_id))
        return {"task_id": task_id, "message": "任务已创建，正在后台重建索引"}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"创建索引重建任务失败: {exc}")


@router.get("/api/groups/{group_id}/search-index/status")
def search_index_status(group_id: str):
    """索引状态：total/indexed/ready，前端据此提示「先建索引」。"""
    return _search_index_status(group_id)


def configure(
    *,
    download_topic_archive_response: Any,
    remove_sqlite_file: Any,
) -> None:
    """把 main 侧两项共用能力绑进本模块（幂等，重复调用以最后一次为准）。"""
    globals()["download_topic_archive_response"] = download_topic_archive_response
    # 搬过来的正文里沿用 main 的私有名（`_download_topic_archive_response`），
    # 这里同步一份别名，避免为了改个下划线去动 900 行正文。
    globals()["_download_topic_archive_response"] = download_topic_archive_response
    globals()["remove_sqlite_file"] = remove_sqlite_file


download_topic_archive_response = _not_configured("download_topic_archive_response")
_download_topic_archive_response = _not_configured("download_topic_archive_response")
remove_sqlite_file = _not_configured("remove_sqlite_file")
