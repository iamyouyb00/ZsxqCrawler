"""图片 Binary Blob 入库存储。

策略（基于真实数据修正）：
- 仅当原图字节数 > 3MB 时尝试视觉无损压缩（WebP q90），否则原样入库（小图转 WebP 反而变大）。
- 压缩源必须是 original_url 下载的原图，不是本地 thumbnail/large 缓存。
- 动图（GIF/APNG/动画 WebP）跳过压缩，原样入库，避免丢失动画。
- 压缩后仍 >= 3MB 或压缩失败时原样入库并打 oversized/failed 标记，保证不丢数据。

三库 images 表统一新增列（可空，兼容旧库）：
    image_data BLOB, content_type TEXT, image_hash TEXT, stored_hash TEXT,
    original_size INTEGER, stored_size INTEGER, compression TEXT,
    oversized INTEGER, stored_at TIMESTAMP,
    blob_skip_at TEXT（已判定不可恢复，永久跳过）, blob_fail_count INTEGER（连续失败次数）
"""

from __future__ import annotations

import hashlib
import io
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

# 大于该字节数才尝试压缩（3MB）
COMPRESS_THRESHOLD = 3 * 1024 * 1024

# 数据库连接统一调优：WAL 让「图片入库批量写」与「页面读」互不阻塞，
# 默认回滚日志会在写大 BLOB 时独占锁，把话题详情等读请求冻结数秒到十几秒。
SQLITE_BUSY_TIMEOUT_MS = 5000

# mark_images_unrecoverable 的失败哨兵：区别于「写成功但 0 行受影响」。
# 同进程内第二个写连接持锁时 SQLite 会**立即**返回 database is locked（不等
# busy_timeout，避免自死锁），所以必须由调用方重试，不能假装标记成功。
SKIP_MARK_FAILED = -1


def tune_sqlite_conn(conn: sqlite3.Connection, busy_timeout_ms: int = SQLITE_BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """开启 WAL 与 busy_timeout；失败（如库被长期锁住）时保持原状不中断调用方。"""
    try:
        conn.execute("PRAGMA busy_timeout=%d;" % int(busy_timeout_ms))
        conn.execute("PRAGMA journal_mode=WAL;")
    except sqlite3.Error:
        pass
    return conn

# Pillow 可选导入：未安装时压缩功能不可用，但原样入库仍可工作
try:
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = 100_000_000  # 放宽但设上限，避免解压炸弹
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 环境缺依赖时降级
    Image = None  # type: ignore
    UnidentifiedImageError = Exception  # type: ignore
    _PIL_AVAILABLE = False

# 新增列定义：列名 -> SQLite 类型
BLOB_COLUMNS: Dict[str, str] = {
    "image_data": "BLOB",
    "content_type": "TEXT",
    "image_hash": "TEXT",
    "stored_hash": "TEXT",
    "original_size": "INTEGER",
    "stored_size": "INTEGER",
    "compression": "TEXT",
    "oversized": "INTEGER DEFAULT 0",
    "stored_at": "TIMESTAMP",
    # 已确认不可恢复（话题已删除/图片已不存在/多次抓取失败）的时间，标记后永久跳过
    "blob_skip_at": "TEXT",
    # 连续抓取失败次数，达到阈值才标记 blob_skip_at
    "blob_fail_count": "INTEGER DEFAULT 0",
}

# 读取图片详情时必须排除的 BLOB 列（防止列表查询把二进制拉进内存）
BLOB_ONLY_COLUMN = "image_data"

# images 表结构版本：URL 历史补齐只随版本升级执行一次。
IMAGE_BLOB_SCHEMA_VERSION = 1


@dataclass
class PreparedImage:
    """准备好入库的图片数据。"""

    data: bytes
    content_type: str
    image_hash: str
    stored_hash: str
    original_size: int
    stored_size: int
    compression: str
    oversized: int

    def columns(self) -> Dict[str, Any]:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        return {
            "image_data": self.data,
            "content_type": self.content_type,
            "image_hash": self.image_hash,
            "stored_hash": self.stored_hash,
            "original_size": self.original_size,
            "stored_size": self.stored_size,
            "compression": self.compression,
            "oversized": self.oversized,
            "stored_at": now,
        }


def is_pil_available() -> bool:
    return _PIL_AVAILABLE


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare_for_storage(
    raw: bytes,
    source_content_type: str = "",
) -> PreparedImage:
    """根据大小决定是否压缩，返回最终入库字节与元数据。

    压缩只在原图 > COMPRESS_THRESHOLD 且非动图且能成功转 WebP q90 且结果 < 3MB 时生效。
    其余情况原样入库。
    """
    original_size = len(raw)
    image_hash = sha256_bytes(raw)
    content_type = (source_content_type or "").lower() or _guess_content_type(raw)

    if original_size <= COMPRESS_THRESHOLD:
        return PreparedImage(
            data=raw,
            content_type=content_type,
            image_hash=image_hash,
            stored_hash=image_hash,
            original_size=original_size,
            stored_size=original_size,
            compression="none",
            oversized=0,
        )

    # 大图：尝试视觉无损压缩
    if not _PIL_AVAILABLE:
        return PreparedImage(
            data=raw,
            content_type=content_type,
            image_hash=image_hash,
            stored_hash=image_hash,
            original_size=original_size,
            stored_size=original_size,
            compression="failed",
            oversized=1,
        )

    try:
        image = Image.open(io.BytesIO(raw))
        frame_count = getattr(image, "n_frames", 1)
        if frame_count > 1:
            return PreparedImage(
                data=raw,
                content_type=content_type,
                image_hash=image_hash,
                stored_hash=image_hash,
                original_size=original_size,
                stored_size=original_size,
                compression="skip_animated",
                oversized=1,
            )

        rgb = image.convert("RGB") if image.mode not in ("RGB", "L") else image
        buffer = io.BytesIO()
        rgb.save(buffer, format="WEBP", quality=90, method=6)
        compressed = buffer.getvalue()

        if len(compressed) < COMPRESS_THRESHOLD:
            return PreparedImage(
                data=compressed,
                content_type="image/webp",
                image_hash=image_hash,
                stored_hash=sha256_bytes(compressed),
                original_size=original_size,
                stored_size=len(compressed),
                compression="webp_q90",
                oversized=0,
            )
        # 压缩后仍超限：存原图（不存更大的压缩结果）
        return PreparedImage(
            data=raw,
            content_type=content_type,
            image_hash=image_hash,
            stored_hash=image_hash,
            original_size=original_size,
            stored_size=original_size,
            compression="oversized",
            oversized=1,
        )
    except Exception:
        return PreparedImage(
            data=raw,
            content_type=content_type,
            image_hash=image_hash,
            stored_hash=image_hash,
            original_size=original_size,
            stored_size=original_size,
            compression="failed",
            oversized=1,
        )


def _guess_content_type(raw: bytes) -> str:
    """无 Content-Type 时按文件头猜测。"""
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:8] == b"\x89\x50\x4e\x47":
        return "image/png"
    if raw[:3].upper() == b"BM":
        return "image/bmp"
    return "application/octet-stream"


# 知识星球防盗链占位图：固定 1734 字节 / 240x173 / 以下 MD5
PLACEHOLDER_IMAGE_MD5 = "d0d63863703b559f1007f6ab056dcb3e"


def is_placeholder_image(raw: bytes) -> bool:
    """识别知识星球“未经允许不可引用”占位图，防止其被当作真图缓存/入库。"""
    if not raw:
        return False
    if hashlib.md5(raw).hexdigest() == PLACEHOLDER_IMAGE_MD5:
        return True
    if len(raw) > 8192:
        return False
    try:
        import io as _io

        with Image.open(_io.BytesIO(raw)) as image:
            return image.size == (240, 173)
    except Exception:
        return False


def looks_like_image(raw: bytes) -> bool:
    """按文件头判断字节内容是否像图片，并拒绝防盗链占位图入库。"""
    if not raw or len(raw) < 12:
        return False
    if is_placeholder_image(raw):
        return False
    return _guess_content_type(raw) != "application/octet-stream"


def preferred_image_url(image_data: Dict[str, Any]) -> str:
    """按 original → large → thumbnail 选择可下载的图片 URL。"""
    if not isinstance(image_data, dict):
        return ""
    for key in ("original", "large", "thumbnail"):
        variant = image_data.get(key)
        if not isinstance(variant, dict):
            continue
        url = variant.get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return ""


def _backfill_missing_original_urls(conn: sqlite3.Connection, table: str) -> int:
    """执行 URL 补齐但不提交，供迁移逻辑与公开 helper 复用。"""
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if "original_url" not in columns:
        return 0
    fallback_columns = [
        column for column in ("large_url", "thumbnail_url") if column in columns
    ]
    if not fallback_columns:
        return 0
    fallback_parts = [f"NULLIF(TRIM({column}), '')" for column in fallback_columns]
    fallback_expr = (
        fallback_parts[0]
        if len(fallback_parts) == 1
        else "COALESCE(" + ", ".join(fallback_parts) + ")"
    )
    cursor = conn.execute(
        f"UPDATE {table} SET original_url={fallback_expr} "
        f"WHERE (original_url IS NULL OR TRIM(original_url)='')"
    )
    return cursor.rowcount or 0


def backfill_missing_original_urls(conn: sqlite3.Connection, table: str = "images") -> int:
    """把历史数据中缺失的 original_url 补齐为 large/thumbnail URL。"""
    try:
        updated = _backfill_missing_original_urls(conn, table)
        conn.commit()
        return updated
    except sqlite3.Error:
        conn.rollback()
        return 0


def _pending_index_name(table: str) -> str:
    """待入库部分索引名；三库同构，按表名区分以便共用一套 DDL。"""
    return f"idx_{table}_pending"


def ensure_image_indexes(conn: sqlite3.Connection, table: str = "images") -> bool:
    """建立待入库查询的部分索引（幂等）。返回是否新建。

    真实库实测（8015 张、327MB）：``count_pending`` 17.8ms → 0.1ms，
    ``list_pending_images_recent(50)`` 30.9ms → 6.5ms。回填任务每批结束都要
    统计一次 pending，没有索引时单次统计就是一次全表扫。

    WHERE 必须与 ``list_pending_images_recent`` / ``_count_pending_images``
    的筛选条件**完全一致**，SQLite 才会采用部分索引：条件放宽（例如去掉 URL
    或 ``blob_skip_at`` 判断）会让计划器改走索引全扫，实测反而从 17.8ms 变成
    28ms，比不加索引还慢。这里的 DDL 由同一个 ``_pending_url_expression``
    生成，避免两边写法漂移。

    只建这一条索引：``get_storage_stats`` 的聚合无法用部分索引覆盖
    （``image_data`` 为空的行仍有历史 ``stored_size``/``original_size``，
    实测 7298 行），强行加索引起不到作用还要多写一份键。
    """
    name = _pending_index_name(table)
    try:
        if has_table(conn, table):
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)
            ).fetchone()
            if exists:
                return False
            url_expr = _pending_url_expression(conn, table)
            if not has_column(conn, table, "blob_skip_at"):
                return False
            # 老库可能没有 topic_id：退化为只按 image_id 建键，索引仍可用于统计
            key_columns = "topic_id DESC, image_id DESC" if has_column(conn, table, "topic_id") else "image_id DESC"
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {name} ON {table}({key_columns}) "
                f"WHERE image_data IS NULL AND ({url_expr}) IS NOT NULL "
                f"AND ({url_expr}) != '' AND blob_skip_at IS NULL"
            )
            conn.commit()
            return True
    except sqlite3.Error:
        # 索引只是加速手段，建不出来（旧库缺列/锁冲突）不能阻断入库链路
        pass
    return False


def _pending_url_expression(conn: sqlite3.Connection, table: str, alias: str = "") -> str:
    """返回待入库查询使用的 URL 兜底表达式，兼容缺少 URL 列的旧表。"""
    prefix = f"{alias}." if alias else ""
    try:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        columns = set()
    available = [
        column for column in ("original_url", "large_url", "thumbnail_url")
        if column in columns
    ]
    if not available:
        return f"{prefix}original_url"
    parts = [f"NULLIF(TRIM({prefix}{column}), '')" for column in available]
    return parts[0] if len(parts) == 1 else "COALESCE(" + ", ".join(parts) + ")"


def migrate_images_columns(conn: sqlite3.Connection, table: str = "images") -> int:
    """给指定库的 images 表补齐 BLOB 列。返回新增列数。

    幂等：已存在的列跳过。适用于话题库/文件库/专栏库。
    历史 URL 补齐仅随 schema 版本变化执行，避免每次启动全表 UPDATE。
    """
    # 顺手把连接切到 WAL：批量写大 BLOB 时不再独占锁冻住所有读请求
    tune_sqlite_conn(conn)
    previous_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    added = 0
    for name, col_type in BLOB_COLUMNS.items():
        if name in existing:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")
        added += 1
    if added:
        conn.commit()
    # 兼容历史误入库：把 content_type 非图片的行清空 BLOB，使其重新进入待入库队列
    try:
        conn.execute(
            f"UPDATE {table} SET image_data=NULL, content_type=NULL, image_hash=NULL, "
            f"stored_hash=NULL WHERE image_data IS NOT NULL "
            f"AND (content_type IS NULL OR content_type NOT LIKE 'image/%')"
        )
        conn.commit()
    except sqlite3.Error:
        pass
    # 仅首次升级或确实新增列时补齐历史 URL；失败则不推进版本，下次启动重试。
    if added or previous_version < IMAGE_BLOB_SCHEMA_VERSION:
        try:
            _backfill_missing_original_urls(conn, table)
            next_version = max(previous_version, IMAGE_BLOB_SCHEMA_VERSION)
            conn.execute(f"PRAGMA user_version = {next_version}")
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
    # 待入库查询的部分索引：与列迁移解耦、每次调用都幂等检查，
    # 老库（BLOB 列已齐但没索引）也能在下次打开时补上。
    ensure_image_indexes(conn, table)
    return added


def is_stored(conn: sqlite3.Connection, image_id: int, table: str = "images") -> bool:
    """判断图片是否已入库（有 BLOB，且 content_type 是有效图片类型）。

    若历史数据曾把 HTML 错误页写进来（content_type 非 image/*），视为未入库，
    让回填任务有机会用正确内容覆盖修正。
    """
    try:
        row = conn.execute(
            f"SELECT content_type FROM {table} "
            f"WHERE image_id=? AND image_data IS NOT NULL AND length(image_data)>0",
            (image_id,),
        ).fetchone()
        if row is None:
            return False
        content_type = (row[0] or "").lower()
        return content_type.startswith("image/")
    except sqlite3.Error:
        return False


def store_image(
    conn: sqlite3.Connection,
    image_id: int,
    raw: bytes,
    source_content_type: str = "",
    table: str = "images",
) -> bool:
    """把处理好的图片字节写入指定 image_id。成功返回 True。"""
    if image_id is None or not raw or is_placeholder_image(raw):
        return False
    prepared = prepare_for_storage(raw, source_content_type)
    values = prepared.columns()
    base_assignments = ", ".join(f"{key}=?" for key in values)
    params = list(values.values()) + [image_id]
    # 入库成功即视为已恢复：同时清掉失败计数与“永久跳过”标记
    try:
        conn.execute(
            f"UPDATE {table} SET {base_assignments}, "
            f"blob_skip_at=NULL, blob_fail_count=0 WHERE image_id=?",
            params,
        )
        conn.commit()
        return True
    except sqlite3.OperationalError:
        # 旧库尚未迁移出 blob_skip_at/blob_fail_count 列：退回只写 BLOB 列
        try:
            conn.execute(
                f"UPDATE {table} SET {base_assignments} WHERE image_id=?",
                params,
            )
            conn.commit()
            return True
        except sqlite3.Error:
            return False
    except sqlite3.Error:
        return False


def get_image(
    conn: sqlite3.Connection, image_id: int, table: str = "images"
) -> Optional[Tuple[bytes, str]]:
    """按 image_id 读取单张图片。只读取必要列。"""
    try:
        row = conn.execute(
            f"SELECT image_data, content_type FROM {table} "
            f"WHERE image_id=? AND image_data IS NOT NULL",
            (image_id,),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    content = bytes(row[0])
    # 拒绝历史误入库的 HTML/非图片内容，让前端显示占位而不是损坏的响应
    if not looks_like_image(content):
        return None
    return content, (row[1] if (row[1] or "").startswith("image/") else _guess_content_type(content))


def get_storage_stats(conn: sqlite3.Connection, table: str = "images") -> Dict[str, Any]:
    """统计图片入库情况（不读取 BLOB 内容）。"""
    try:
        row = conn.execute(
            f"SELECT COUNT(*), "
            f"SUM(CASE WHEN image_data IS NOT NULL THEN 1 ELSE 0 END), "
            f"COALESCE(SUM(stored_size),0), COALESCE(SUM(original_size),0), "
            f"SUM(CASE WHEN compression='webp_q90' THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN oversized=1 THEN 1 ELSE 0 END) "
            f"FROM {table}"
        ).fetchone()
    except sqlite3.Error:
        return {"total": 0, "stored": 0, "stored_mb": 0, "original_mb": 0, "compressed": 0, "oversized": 0}
    total, stored, stored_size, original_size, compressed, oversized = row
    return {
        "total": total or 0,
        "stored": stored or 0,
        "stored_mb": round((stored_size or 0) / 1024 / 1024, 2),
        "original_mb": round((original_size or 0) / 1024 / 1024, 2),
        "compressed": compressed or 0,
        "oversized": oversized or 0,
    }


def list_pending_images(
    conn: sqlite3.Connection,
    url_column: str = "original_url",
    limit: int = 100,
    table: str = "images",
    after_image_id: int = 0,
    skip_marked: bool = False,
) -> List[Tuple[int, str]]:
    """列出尚未入库且有可用 URL 的图片，供批量补入库使用。

    按 image_id 升序稳定分页。after_image_id 用于游标推进：调用方处理完一批后
    把最后一条 image_id 作为下一轮的起点，避免持续失败的图片被反复选中导致死循环。
    ``skip_marked=True`` 时排除已标记不可恢复（blob_skip_at 非空）的图片，即永久跳过。
    """
    url_expr = (
        _pending_url_expression(conn, table)
        if url_column == "original_url"
        else url_column
    )
    where = [
        "image_data IS NULL",
        "image_id > ?",
        f"({url_expr}) IS NOT NULL",
        f"({url_expr}) != ''",
    ]
    params: List[Any] = [after_image_id]
    if skip_marked:
        where.append("blob_skip_at IS NULL")
    params.append(limit)
    try:
        return [
            (row[0], row[1])
            for row in conn.execute(
                f"SELECT image_id, {url_expr} FROM {table} "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY image_id ASC LIMIT ?",
                params,
            )
        ]
    except sqlite3.Error:
        return []


def list_pending_images_with_topic(
    conn: sqlite3.Connection,
    limit: int = 100,
    after_image_id: int = 0,
    table: str = "images",
    skip_marked: bool = False,
) -> List[Tuple[int, str, str]]:
    """列出尚未入库的图片并带出所属话题，返回 (image_id, url, topic_id)。

    与 list_pending_images 分页规则一致；额外的 topic_id 供调用方在图片链接
    过期（知识星球签名 URL 的 e 参数过期）时重新拉取话题详情刷新链接。
    表结构没有 topic_id 列时返回空列表，由调用方回退到旧查询。
    """
    url_expr = _pending_url_expression(conn, table)
    where = [
        "image_data IS NULL",
        "image_id > ?",
        f"({url_expr}) IS NOT NULL",
        f"({url_expr}) != ''",
    ]
    params: List[Any] = [after_image_id]
    if skip_marked:
        where.append("blob_skip_at IS NULL")
    params.append(limit)
    try:
        return [
            (int(row[0]), str(row[1] or ""), str(row[2] or ""))
            for row in conn.execute(
                f"SELECT image_id, {url_expr}, topic_id FROM {table} "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY image_id ASC LIMIT ?",
                params,
            )
        ]
    except sqlite3.Error:
        return []


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    """判断库里是否存在指定表（文件库/专栏库不一定有 topics 表）。"""
    try:
        return (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            is not None
        )
    except sqlite3.Error:
        return False


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """判断表是否有指定列。"""
    try:
        return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


def list_pending_images_recent(
    conn: sqlite3.Connection,
    limit: int = 50,
    after_create_time: str = "",
    after_image_id: int = 0,
    table: str = "images",
    skip_marked: bool = True,
    topic_id: Optional[int] = None,
) -> List[Tuple[int, str, str, str]]:
    """按话题创建时间倒序取待入库图片（新话题优先），返回 (image_id, url, topic_id, create_time)。

    image_id 并非时间序（知识星球的 id 区间与时间无关），按它升序会让新话题图片
    永远排在数千张历史死链之后。这里改为按所属话题的 create_time 倒序，
    以 (create_time, image_id) 作为游标稳定翻页；没有 topics 表或没有该列时
    退化为 image_id 倒序（仍是「尽量新」的顺序）。
    """
    url_expr = _pending_url_expression(conn, table, alias="i")
    where = ["i.image_data IS NULL", f"({url_expr}) IS NOT NULL", f"({url_expr}) != ''"]
    params: List[Any] = []
    if skip_marked:
        where.append("i.blob_skip_at IS NULL")
    if topic_id is not None:
        if not has_column(conn, table, "topic_id"):
            return []
        where.append("CAST(i.topic_id AS TEXT) = ?")
        params.append(str(topic_id))

    use_topic_time = (
        has_table(conn, "topics")
        and has_table(conn, table)
        and has_column(conn, "topics", "create_time")
    )
    topic_expr = "COALESCE(i.topic_id, '')" if has_column(conn, table, "topic_id") else "''"

    if use_topic_time:
        select = (
            f"SELECT i.image_id, {url_expr}, {topic_expr}, "
            f"COALESCE(t.create_time, '') FROM {table} i "
            f"LEFT JOIN topics t ON t.topic_id = i.topic_id"
        )
        if after_create_time:
            where.append(
                "(COALESCE(t.create_time,'') < ? OR "
                "(COALESCE(t.create_time,'') = ? AND i.image_id < ?))"
            )
            params.extend([after_create_time, after_create_time, after_image_id])
        order = "ORDER BY COALESCE(t.create_time,'') DESC, i.image_id DESC"
    else:
        select = f"SELECT i.image_id, {url_expr}, {topic_expr}, '' FROM {table} i"
        if after_image_id:
            where.append("i.image_id < ?")
            params.append(after_image_id)
        order = "ORDER BY i.image_id DESC"

    params.append(limit)
    try:
        return [
            (int(row[0]), str(row[1] or ""), str(row[2] or ""), str(row[3] or ""))
            for row in conn.execute(
                f"{select} WHERE {' AND '.join(where)} {order} LIMIT ?", params
            )
        ]
    except sqlite3.Error:
        return []


def get_topic_image_status_map(
    conn: sqlite3.Connection, topic_ids: List[int], table: str = "images"
) -> Dict[int, Dict[str, int]]:
    """一次查询多个话题的图片计数，避免话题列表产生 N+1 请求。"""
    result: Dict[int, Dict[str, int]] = {}
    ids = list(dict.fromkeys(int(item) for item in topic_ids))
    if not ids or not has_column(conn, table, "topic_id"):
        return result
    try:
        url_expr = _pending_url_expression(conn, table)
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT CAST(topic_id AS INTEGER), COUNT(*), "
            f"SUM(CASE WHEN image_data IS NOT NULL AND length(image_data) > 0 THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN image_data IS NULL AND ({url_expr}) IS NOT NULL AND ({url_expr}) != '' THEN 1 ELSE 0 END) "
            f"FROM {table} WHERE CAST(topic_id AS TEXT) IN ({placeholders}) GROUP BY CAST(topic_id AS INTEGER)",
            [str(item) for item in ids],
        ).fetchall()
        for topic_id, total, local, network in rows:
            result[int(topic_id)] = {
                "total": int(total or 0), "local": int(local or 0), "network": int(network or 0)
            }
    except sqlite3.Error:
        pass
    return result


def get_topic_image_status(conn: sqlite3.Connection, topic_id: int, table: str = "images") -> Dict[str, int]:
    """统计单话题的本地图片与网络图片数量。"""
    result = {"total": 0, "local": 0, "network": 0}
    try:
        if not has_column(conn, table, "topic_id"):
            return result
        url_expr = _pending_url_expression(conn, table)
        row = conn.execute(
            f"SELECT COUNT(*), "
            f"SUM(CASE WHEN image_data IS NOT NULL AND length(image_data) > 0 THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN image_data IS NULL AND ({url_expr}) IS NOT NULL AND ({url_expr}) != '' THEN 1 ELSE 0 END) "
            f"FROM {table} WHERE CAST(topic_id AS TEXT) = ?",
            (str(topic_id),),
        ).fetchone()
        result = {
            "total": int(row[0] or 0),
            "local": int(row[1] or 0),
            "network": int(row[2] or 0),
        }
    except sqlite3.Error:
        pass
    return result


def clear_topic_image_blobs(conn: sqlite3.Connection, topic_id: int, table: str = "images") -> int:
    """删除单话题已保存的 BLOB 与状态，保留 URL 元数据以便恢复网络展示。"""
    try:
        if not has_column(conn, table, "topic_id"):
            return 0
        assignments = (
            "image_data=NULL, content_type=NULL, image_hash=NULL, "
            "stored_hash=NULL, stored_size=NULL, compression=NULL, oversized=NULL, "
            "stored_at=NULL, blob_skip_at=NULL, blob_fail_count=0"
        )
        if has_column(conn, table, "local_path"):
            assignments += ", local_path=NULL"
        cursor = conn.execute(
            f"UPDATE {table} SET {assignments} "
            f"WHERE CAST(topic_id AS TEXT) = ? "
            f"AND (image_data IS NOT NULL OR blob_skip_at IS NOT NULL OR COALESCE(blob_fail_count, 0) > 0)",
            (str(topic_id),),
        )
        conn.commit()
        return cursor.rowcount or 0
    except sqlite3.Error:
        return 0


def mark_images_unrecoverable(
    conn: sqlite3.Connection,
    skipped_at: str,
    image_id: int = 0,
    topic_id: str = "",
    table: str = "images",
) -> int:
    """把确认取不到的图片标记为不可恢复（blob_skip_at），后续补齐时永久跳过。

    传 topic_id 时批量标记该话题下所有待入库图片（话题已删除场景），
    传 image_id 时只标记单张（话题仍在但图片已不存在）。

    返回三态，调用方必须区分：
    - `>= 0`：写库成功，值即受影响行数（0 表示本来就没有待入库的行，属正常）
    - `SKIP_MARK_FAILED`(-1)：**写库失败**（多为 database is locked、列缺失）。
      此时标记**没有落库**，图片仍留在待入库集合里，调用方不能把它算成"已跳过"，
      否则日志会虚报跳过、下一轮还会重新请求这些死链。
    """
    if not skipped_at or (not image_id and not topic_id):
        return 0
    sql = (
        f"UPDATE {table} SET blob_skip_at=? WHERE topic_id=? AND image_data IS NULL"
        if topic_id
        else f"UPDATE {table} SET blob_skip_at=? WHERE image_id=? AND image_data IS NULL"
    )
    arg = topic_id if topic_id else image_id
    # 同进程抢写锁时 SQLite 立即报 locked，busy_timeout 不生效，这里做有界重试：
    # 一次锁冲突不该让整组图片只停留在"日志说跳过、库里没标记"的假成功状态。
    for attempt, delay in enumerate((0.0, 0.2, 0.5, 1.0)):
        try:
            cursor = conn.execute(sql, (skipped_at, arg))
            conn.commit()
            return cursor.rowcount or 0
        except sqlite3.Error:
            if delay:
                time.sleep(delay)
            if attempt == 3:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                return SKIP_MARK_FAILED
    return SKIP_MARK_FAILED


def mark_image_failure(
    conn: sqlite3.Connection,
    image_id: int,
    fail_limit: int,
    skipped_at: str,
    table: str = "images",
    mark_skip: bool = True,
) -> bool:
    """记录一次抓取失败，连续失败达到 fail_limit 次后标记为永久跳过。

    单次失败（网络抖动、偶发 403）不计入跳过，避免把可恢复的图片钉死；
    返回 True 表示本次已写入 blob_skip_at。

    ``mark_skip=False`` 只累计失败次数、永不写 blob_skip_at，供**临时故障**
    使用：平台风控（1059）会自行恢复，若同样计入阈值就会把本来可下载的图片
    永久判死（实测：同一张图连续 3 次撞上 1059 即被跳过，之后重试入口也救不回
    新一轮风控期间的表现）。计数仍要累计，否则任务无法判断是否在空转。
    """
    if fail_limit <= 0 or not image_id:
        return False
    try:
        conn.execute(
            f"UPDATE {table} SET blob_fail_count = COALESCE(blob_fail_count, 0) + 1 "
            f"WHERE image_id=? AND image_data IS NULL",
            (image_id,),
        )
        row = conn.execute(
            f"SELECT blob_fail_count FROM {table} WHERE image_id=?", (image_id,)
        ).fetchone()
        count = int(row[0] or 0) if row else 0
        if mark_skip and count >= fail_limit:
            conn.execute(
                f"UPDATE {table} SET blob_skip_at=? WHERE image_id=? AND image_data IS NULL",
                (skipped_at, image_id),
            )
            conn.commit()
            return True
        conn.commit()
        return False
    except sqlite3.Error:
        return False


def clear_skip_marks(conn: sqlite3.Connection, table: str = "images") -> int:
    """清除“永久跳过”标记，供手动重试入口使用，返回重置行数。"""
    try:
        cursor = conn.execute(
            f"UPDATE {table} SET blob_skip_at=NULL, blob_fail_count=0 "
            f"WHERE blob_skip_at IS NOT NULL OR COALESCE(blob_fail_count, 0) > 0"
        )
        conn.commit()
        return cursor.rowcount or 0
    except sqlite3.Error:
        return 0


def has_topic_column(conn: sqlite3.Connection, table: str = "images") -> bool:
    """判断图片表是否存在 topic_id 列，用于选择带话题的待入库查询。"""
    try:
        return any(row[1] == "topic_id" for row in conn.execute(f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


def update_image_url(conn: sqlite3.Connection, image_id: int, url: str, table: str = "images") -> bool:
    """把图片的原图 URL 更新为最新链接（刷新过期签名）。"""
    if not url:
        return False
    try:
        cursor = conn.execute(
            f"UPDATE {table} SET original_url=? WHERE image_id=?",
            (url, image_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    except sqlite3.Error:
        return False


def update_image_urls_bulk(
    conn: sqlite3.Connection,
    urls: Dict[str, str],
    table: str = "images",
) -> int:
    """按 ``{image_id: url}`` 批量回写最新签名链接，只提交一次。

    刷新话题详情一次会拿到该话题**全部**图片的新签名，但下载是按图片逐张推进的；
    如果只回写当前这一张，同一话题里排在轮次之外的图片下次还得再刷新一遍详情。
    批量回写把「一次刷新换全部链接」真正落实，直接减少平台请求量（也是 1059 的来源之一）。
    """
    if not urls:
        return 0
    updated = 0
    try:
        for raw_id, url in urls.items():
            if not url:
                continue
            try:
                image_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            cursor = conn.execute(
                f"UPDATE {table} SET original_url=? WHERE image_id=?",
                (url, image_id),
            )
            updated += max(cursor.rowcount, 0)
        conn.commit()
        return updated
    except sqlite3.Error:
        return 0


def find_image_ids_by_url(conn: sqlite3.Connection, url: str, table: str = "images") -> List[int]:
    """按 URL（original/large/thumbnail 任一）查找尚未入库的图片 ID。"""
    if not url:
        return []
    try:
        return [
            row[0]
            for row in conn.execute(
                f"SELECT image_id FROM {table} "
                f"WHERE image_data IS NULL AND "
                f"(original_url=? OR large_url=? OR thumbnail_url=?)",
                (url, url, url),
            )
        ]
    except sqlite3.Error:
        return []


def fetch_url(url: str, timeout: int = 30, cookie: Optional[str] = None) -> Optional[Tuple[bytes, str]]:
    """安全下载原图字节；复用图片缓存的 URL、DNS、重定向与大小限制。"""
    if not url:
        return None
    try:
        # 延迟导入避免 image_cache_manager 与当前模块的初始化循环依赖。
        from .image_cache_manager import download_image_bytes

        return download_image_bytes(url, timeout=timeout, cookie=cookie)
    except Exception:
        return None


def backfill_from_bytes(
    conn: sqlite3.Connection,
    items: List[Tuple[int, bytes, str]],
    table: str = "images",
) -> Dict[str, int]:
    """批量把 (image_id, 字节, content_type) 入库。返回成功/跳过/失败计数。

    已入库的 image_id 会跳过，避免重复下载/压缩。
    """
    result = {"stored": 0, "skipped": 0, "failed": 0}
    for image_id, raw, content_type in items:
        if is_stored(conn, image_id, table):
            result["skipped"] += 1
            continue
        if store_image(conn, image_id, raw, content_type, table):
            result["stored"] += 1
        else:
            result["failed"] += 1
    return result
