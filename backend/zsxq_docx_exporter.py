# -*- coding: utf-8 -*-
"""把知识星球话题详情渲染为 Word(.docx)。

设计要点：

- 与 PDF 导出共用同一份话题详情结构，避免两套字段解析逻辑各自漂移。
- 图片**内嵌**进 docx（不产生旁目录），单文件即可离线阅读。
- 图片二进制由调用方提供的 resolver 供给：默认实现优先读 SQLite 的 BLOB，
  未入库时才回退远程下载，因此导出速度取决于本地已入库比例，
  也不会因为平台图片签名过期而整篇缺图。
"""

import io
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

# 单张图片在文档中的最大显示宽度（CM）。A4 正文区约 16cm，留出边距。
_MAX_IMAGE_WIDTH_CM = 15.0
# 单张图片字节上限，避免一张超大图把文档撑到不可用。
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
# 文档内最多嵌入的图片数量，防止极端话题把内存打满。
_MAX_IMAGES_PER_TOPIC = 60


class _HTMLTextExtractor(HTMLParser):
    """把话题的 HTML 片段还原成纯文本，保留段落/换行语义。"""

    _BLOCK_TAGS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def clean_text(value: Any) -> str:
    """把 HTML/任意值规整为可直接写入 docx 的纯文本。

    与 PDF 导出不同，docx 支持完整 Unicode，因此这里**不**丢弃 emoji，
    只清理会导致 XML 非法字符的控制符。
    """
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        text = str(value)
    else:
        text = str(value)
        if "<" in text and ">" in text:
            parser = _HTMLTextExtractor()
            try:
                parser.feed(text)
                parser.close()
                text = "".join(parser.parts)
            except Exception:
                pass

    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    # XML 1.0 不允许除 \t \n \r 之外的控制字符
    text = "".join(
        char for char in text
        if char in "\n\r\t" or ord(char) >= 32
    )
    text = "\n".join(line.strip() for line in text.split("\n"))
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def _owner_name(owner: Any) -> str:
    if not isinstance(owner, dict):
        return ""
    return str(owner.get("name") or owner.get("alias") or owner.get("user_id") or "").strip()


# ----------------------- 图片解析 -----------------------

ImageResolver = Callable[[Dict[str, Any]], Optional[Tuple[bytes, str]]]


def _image_candidates(image: Dict[str, Any]) -> List[str]:
    """按「原始 → 大图 → 缩略图」优先级列出可用 URL。"""
    urls: List[str] = []
    for key in ("original", "large", "thumbnail"):
        value = image.get(key) or {}
        if isinstance(value, dict) and value.get("url"):
            urls.append(str(value["url"]))
    direct = image.get("url")
    if isinstance(direct, str) and direct:
        urls.append(direct)
    return urls


def _add_image(doc: Any, image: Dict[str, Any], resolver: Optional[ImageResolver]) -> bool:
    """尝试把一张图片写入文档；成功返回 True。"""
    if resolver is None:
        return False
    try:
        payload = resolver(image)
    except Exception:
        return False
    if not payload:
        return False

    raw, _content_type = payload
    if not raw or len(raw) > _MAX_IMAGE_BYTES:
        return False

    try:
        doc.add_picture(io.BytesIO(raw), width=Pt(_MAX_IMAGE_WIDTH_CM * 28.35))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        return True
    except Exception:
        # 损坏/不支持的图片格式不应该让整篇导出失败
        return False


def _add_images(doc: Any, images: Any, resolver: Optional[ImageResolver],
                caption: str = "") -> int:
    """批量写入图片，返回成功嵌入的数量。"""
    if not isinstance(images, list) or not images:
        return 0
    if caption:
        doc.add_paragraph(caption, style="Caption")
    added = 0
    for image in images[:_MAX_IMAGES_PER_TOPIC]:
        if not isinstance(image, dict):
            continue
        if _add_image(doc, image, resolver):
            added += 1
    return added


# ----------------------- 文本段落 -----------------------

def _add_labeled_text(doc: Any, label: str, value: Any) -> None:
    text = clean_text(value)
    if not text:
        return
    if label:
        paragraph = doc.add_paragraph()
        run = paragraph.add_run(label)
        run.bold = True
        run.font.color.rgb = RGBColor(0x25, 0x63, 0xEB)
    for line in text.split("\n"):
        doc.add_paragraph(line or "")


def _add_meta(doc: Any, parts: List[str]) -> None:
    filtered = [part for part in parts if part]
    if not filtered:
        return
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(" · ".join(filtered))
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)


def _add_comment(doc: Any, comment: Dict[str, Any], depth: int,
                 resolver: Optional[ImageResolver]) -> None:
    if not isinstance(comment, dict):
        return

    owner = _owner_name(comment.get("owner"))
    reply_to = _owner_name(comment.get("repliee"))
    created = str(comment.get("create_time") or "").strip()
    likes = comment.get("likes_count")

    heading_parts: List[str] = []
    if owner:
        heading_parts.append(owner)
    if reply_to:
        heading_parts.append(f"回复 {reply_to}")
    if created:
        heading_parts.append(created)
    if likes:
        heading_parts.append(f"{likes} 赞")

    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.left_indent = Pt(depth * 12)
    run = paragraph.add_run(("↳ " * depth) + (" · ".join(heading_parts) or "匿名"))
    run.bold = depth == 0
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x37, 0x41, 0x51)

    text = clean_text(comment.get("text"))
    if text:
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.left_indent = Pt(depth * 12 + 8)
        for line in text.split("\n"):
            paragraph = doc.add_paragraph()
            paragraph.paragraph_format.left_indent = Pt(depth * 12 + 8)
            paragraph.add_run(line or "").font.size = Pt(10)

    images = comment.get("images")
    if isinstance(images, list) and images:
        for image in images[:10]:
            if not isinstance(image, dict):
                continue
            if _add_image(doc, image, resolver):
                doc.paragraphs[-1].paragraph_format.left_indent = Pt(depth * 12 + 8)

    replies = comment.get("replied_comments") or []
    if isinstance(replies, list):
        for reply in replies:
            _add_comment(doc, reply, depth + 1, resolver)


# ----------------------- 主渲染 -----------------------

def build_topics_docx(
    details: Iterable[Dict[str, Any]],
    *,
    group_id: str,
    include_comments: bool = True,
    include_images: bool = True,
    image_resolver: Optional[ImageResolver] = None,
    page_break_between_topics: bool = True,
) -> bytes:
    """把多个话题详情渲染为单个 .docx 字节串。

    image_resolver(image_dict) -> (bytes, content_type) | None
        None 表示取不到图片，此时跳过该图而不影响其余内容。
    """
    doc = Document()

    # 中文字体：同时设置 ascii/eastAsia，避免 Word 里中文回退成宋体以外的字体
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    try:
        from docx.oxml.ns import qn

        normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    except Exception:
        pass

    heading = doc.add_heading("知识星球话题导出", level=0)
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER

    _add_meta(doc, [
        f"群组 ID：{group_id}",
        f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "仅包含本地数据库中已采集的内容",
    ])

    rendered = 0
    image_count = 0

    for index, detail in enumerate(details):
        if not isinstance(detail, dict):
            continue

        if rendered > 0 and page_break_between_topics:
            doc.add_page_break()

        topic_id = str(detail.get("topic_id") or "").strip()
        talk = detail.get("talk") if isinstance(detail.get("talk"), dict) else {}
        question = detail.get("question") if isinstance(detail.get("question"), dict) else {}
        answer = detail.get("answer") if isinstance(detail.get("answer"), dict) else {}
        article = (talk.get("article") or {}) if isinstance(talk.get("article"), dict) else {}

        title = clean_text(
            detail.get("title")
            or article.get("title")
            or (f"话题 {topic_id}" if topic_id else "未命名话题")
        )
        doc.add_heading(f"{index + 1}. {title}", level=1)

        meta_parts: List[str] = []
        if topic_id:
            meta_parts.append(f"话题 ID：{topic_id}")
        topic_type = clean_text(detail.get("type") or "")
        if topic_type:
            meta_parts.append(f"类型：{topic_type}")
        if detail.get("create_time"):
            meta_parts.append(f"时间：{clean_text(detail.get('create_time'))}")
        if detail.get("likes_count"):
            meta_parts.append(f"{detail['likes_count']} 赞")
        if detail.get("comments_count"):
            meta_parts.append(f"{detail['comments_count']} 评论")
        _add_meta(doc, meta_parts)

        talk_owner = _owner_name(talk.get("owner"))
        if talk_owner:
            _add_meta(doc, [f"作者：{talk_owner}"])

        if question:
            question_owner = _owner_name(question.get("owner"))
            if question_owner:
                _add_meta(doc, [f"提问者：{question_owner}"])
            _add_labeled_text(doc, "问题", question.get("text"))
            if include_images:
                image_count += _add_images(doc, question.get("images"), image_resolver, "问题图片")

        if answer:
            answer_owner = _owner_name(answer.get("owner"))
            if answer_owner:
                _add_meta(doc, [f"回答者：{answer_owner}"])
            _add_labeled_text(doc, "回答", answer.get("text"))
            if include_images:
                image_count += _add_images(doc, answer.get("images"), image_resolver, "回答图片")

        _add_labeled_text(doc, "正文", talk.get("text"))
        if include_images:
            image_count += _add_images(doc, talk.get("images"), image_resolver, "图片")

        files = talk.get("files")
        if isinstance(files, list) and files:
            paragraph = doc.add_paragraph()
            paragraph.add_run("附件").bold = True
            for file_info in files:
                if not isinstance(file_info, dict):
                    continue
                name = clean_text(file_info.get("name") or "")
                if name:
                    doc.add_paragraph(name, style="List Bullet")

        article_url = article.get("article_url") or article.get("inline_article_url")
        if article_url:
            _add_meta(doc, [f"关联文章：{clean_text(article.get('title') or article_url)}"])

        if include_comments:
            comments = detail.get("show_comments") or []
            if isinstance(comments, list) and comments:
                paragraph = doc.add_paragraph()
                run = paragraph.add_run(f"回答/评论（{len(comments)}）")
                run.bold = True
                run.font.color.rgb = RGBColor(0x25, 0x63, 0xEB)
                for comment in comments:
                    _add_comment(doc, comment, 0, image_resolver if include_images else None)

        rendered += 1

    if rendered == 0:
        doc.add_paragraph("未找到可导出的话题。")

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()