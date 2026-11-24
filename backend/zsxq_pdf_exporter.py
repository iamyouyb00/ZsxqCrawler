# -*- coding: utf-8 -*-
"""把知识星球话题详情渲染为可下载的 PDF。"""

from html.parser import HTMLParser
from io import BytesIO
from typing import Any, Dict, Iterable, List
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

_FONT_NAME = "STSong-Light"
_FONT_REGISTERED = False


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _ensure_font() -> None:
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return
    pdfmetrics.registerFont(UnicodeCIDFont(_FONT_NAME))
    _FONT_REGISTERED = True


def _html_to_text(value: str) -> str:
    parser = _HTMLTextExtractor()
    try:
        parser.feed(value)
        parser.close()
        return "".join(parser.parts)
    except Exception:
        return value


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        text = str(value)
    else:
        text = _html_to_text(str(value))

    # ReportLab 内置中文字体不支持 emoji/代理对，去掉控制字符和非 BMP 字符。
    text = "".join(
        char for char in text
        if char in "\n\t" or (32 <= ord(char) < 0x10000)
    )
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = "\n".join(line.strip() for line in text.split("\n"))
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def _paragraph(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text), style)


def _owner_name(owner: Any) -> str:
    if not isinstance(owner, dict):
        return ""
    return str(owner.get("name") or owner.get("alias") or owner.get("user_id") or "").strip()


def _add_labeled_text(story: List[Any], label: str, value: Any,
                      label_style: ParagraphStyle, body_style: ParagraphStyle) -> None:
    text = clean_text(value)
    if not text:
        return
    story.append(_paragraph(label, label_style))
    for line in text.split("\n"):
        story.append(_paragraph(line or " ", body_style))
    story.append(Spacer(1, 5))


def _add_comment(story: List[Any], comment: Dict[str, Any], depth: int,
                 meta_style: ParagraphStyle, body_style: ParagraphStyle,
                 comment_styles: List[ParagraphStyle]) -> None:
    if not isinstance(comment, dict):
        return
    owner = _owner_name(comment.get("owner"))
    reply_to = _owner_name(comment.get("repliee"))
    created = str(comment.get("create_time") or "").strip()
    likes = comment.get("likes_count")

    heading = "↳ " * depth
    if owner:
        heading += owner
    if reply_to:
        heading += f" 回复 {reply_to}"
    if created:
        heading += f" · {created}"
    if likes:
        heading += f" · {likes} 赞"
    if heading:
        story.append(_paragraph(heading or "匿名", meta_style))

    comment_style = comment_styles[min(depth, len(comment_styles) - 1)]
    _add_labeled_text(story, "", comment.get("text"), meta_style, comment_style)

    replies = comment.get("replied_comments") or []
    if isinstance(replies, list):
        for reply in replies:
            _add_comment(story, reply, depth + 1, meta_style, body_style, comment_styles)


def _draw_page_number(canvas: Any, doc: Any) -> None:
    canvas.saveState()
    canvas.setFont(_FONT_NAME, 8)
    canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"第 {doc.page} 页")
    canvas.restoreState()


def build_topics_pdf(
    details: Iterable[Dict[str, Any]],
    *,
    group_id: str,
    include_comments: bool = True,
    page_break_between_topics: bool = True,
) -> bytes:
    """将多个 topic detail 渲染成单个 PDF 字节串。"""
    _ensure_font()

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"知识星球话题导出 - {group_id}",
        author="ZsxqCrawler",
    )

    base = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CNTitle", parent=base["Title"], fontName=_FONT_NAME,
        fontSize=18, leading=24, spaceAfter=10,
    )
    heading_style = ParagraphStyle(
        "CNHeading", parent=base["Heading2"], fontName=_FONT_NAME,
        fontSize=13, leading=18, spaceBefore=8, spaceAfter=6,
    )
    label_style = ParagraphStyle(
        "CNLabel", parent=base["Normal"], fontName=_FONT_NAME,
        fontSize=10, leading=14, textColor="#2563eb", spaceBefore=4,
    )
    meta_style = ParagraphStyle(
        "CNMeta", parent=base["Normal"], fontName=_FONT_NAME,
        fontSize=9, leading=13, textColor="#6b7280", spaceBefore=2,
    )
    body_style = ParagraphStyle(
        "CNBody", parent=base["BodyText"], fontName=_FONT_NAME,
        fontSize=10, leading=16, wordWrap="CJK",
    )
    comment_styles = [
        ParagraphStyle(
            f"CNCommentBody_{depth}",
            parent=body_style,
            leftIndent=depth * 12,
        )
        for depth in range(7)
    ]

    story: List[Any] = [
        _paragraph("知识星球话题打印文档", title_style),
        _paragraph(f"群组 ID：{clean_text(group_id)}", meta_style),
        _paragraph("本 PDF 仅包含本地数据库中已采集的话题、回答与评论文本。", meta_style),
        Spacer(1, 10),
    ]

    rendered = 0
    for index, detail in enumerate(details):
        if not isinstance(detail, dict):
            continue
        if rendered > 0:
            if page_break_between_topics:
                story.append(PageBreak())
            else:
                story.append(Spacer(1, 10))

        topic_id = str(detail.get("topic_id") or "").strip()
        article = ((detail.get("talk") or {}).get("article") or {}) if isinstance(detail.get("talk"), dict) else {}
        title = clean_text(
            detail.get("title")
            or article.get("title")
            or (f"话题 {topic_id}" if topic_id else "未命名话题")
        )
        topic_type = clean_text(detail.get("type") or "")
        created = clean_text(detail.get("create_time") or "")

        story.append(_paragraph(f"{index + 1}. {title}", heading_style))
        meta_parts = []
        if topic_id:
            meta_parts.append(f"话题 ID：{topic_id}")
        if topic_type:
            meta_parts.append(f"类型：{topic_type}")
        if created:
            meta_parts.append(f"时间：{created}")
        if meta_parts:
            story.append(_paragraph(" · ".join(meta_parts), meta_style))

        talk = detail.get("talk") if isinstance(detail.get("talk"), dict) else {}
        question = detail.get("question") if isinstance(detail.get("question"), dict) else {}
        answer = detail.get("answer") if isinstance(detail.get("answer"), dict) else {}

        talk_owner = _owner_name(talk.get("owner"))
        if talk_owner:
            story.append(_paragraph(f"作者：{talk_owner}", meta_style))

        if question:
            question_owner = _owner_name(question.get("owner"))
            if question_owner:
                story.append(_paragraph(f"提问者：{question_owner}", meta_style))
            _add_labeled_text(story, "问题", question.get("text"), label_style, body_style)

        if answer:
            answer_owner = _owner_name(answer.get("owner"))
            if answer_owner:
                story.append(_paragraph(f"回答者：{answer_owner}", meta_style))
            _add_labeled_text(story, "回答", answer.get("text"), label_style, body_style)

        _add_labeled_text(story, "正文", talk.get("text"), label_style, body_style)

        if include_comments:
            comments = detail.get("show_comments") or []
            if isinstance(comments, list) and comments:
                story.append(_paragraph(f"回答/评论（{len(comments)}）", label_style))
                for comment in comments:
                    _add_comment(story, comment, 0, meta_style, body_style, comment_styles)

        rendered += 1

    if rendered == 0:
        story.append(_paragraph("未找到可打印的话题。", body_style))

    doc.build(story, onFirstPage=_draw_page_number, onLaterPages=_draw_page_number)
    return buffer.getvalue()
