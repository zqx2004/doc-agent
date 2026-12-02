# -*- coding: utf-8 -*-
"""文档解析：区分「正文段落」与「表格内容」

之前用 root.iter(w:p) 递归会把表格里的文字也当正文，导致总结里混进
评阅表、测试用例表这类内容。现在按 body 的直接子级区分：
  正文 <w:p>  → paragraphs
  表格 <w:tbl> → table_paragraphs
总结只用 paragraphs，问答检索两者都用。
"""
from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

SUPPORTED = {".docx", ".txt", ".md", ".markdown", ".pdf"}


class ParseError(RuntimeError):
    pass


def _text_of(node) -> str:
    pieces = []
    for sub in node.iter():
        if sub.tag == W + "t":
            pieces.append(sub.text or "")
        elif sub.tag == W + "tab":
            pieces.append("\t")
        elif sub.tag == W + "br":
            pieces.append("\n")
    return "".join(pieces).strip()


def _is_toc_line(text: str) -> bool:
    """目录行：标题 + Tab + 页码，例如「3.2 功能需求分析\t6」"""
    if "\t" not in text:
        return False
    head, _, tail = text.rpartition("\t")
    return bool(head.strip()) and tail.strip().isdigit() and len(tail.strip()) <= 3


def _is_noise(text: str) -> bool:
    """目录、页码、目录标题这类不该进正文的内容

    目录在 docx 里常被合并成一个段落（行间是软换行），所以按行统计：
    超过六成是「标题 + Tab + 页码」就整段判为目录。
    """
    t = text.strip()
    if not t:
        return True
    if t in ("目录", "目 录", "目　录"):
        return True
    if t.isdigit() and len(t) <= 3:
        return True
    # 页码：「— 2 —」「- 2 -」「2 / 20」
    if len(t) <= 12 and re.fullmatch(r"[-—–\s]*(?:\d+)(?:\s*/\s*\d+)?[-—–\s]*", t):
        return True

    lines = [line for line in t.split("\n") if line.strip()]
    if len(lines) >= 2:
        toc_rows = sum(1 for line in lines if _is_toc_line(line))
        if toc_rows / len(lines) >= 0.6:
            return True

    return _is_toc_line(t)


def _docx_parts(data: bytes) -> tuple:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "word/document.xml" not in z.namelist():
                raise ParseError("不是有效的 docx（缺少 document.xml）")
            xml = z.read("word/document.xml")
    except zipfile.BadZipFile as e:
        raise ParseError("文件不是有效的 docx（zip 结构损坏）") from e

    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise ParseError(f"document.xml 解析失败: {e}") from e

    body = root.find(W + "body")
    if body is None:
        raise ParseError("docx 缺少 body")

    paragraphs, table_paragraphs = [], []
    tables = 0

    for child in body:
        tag = child.tag
        if tag == W + "p":
            text = _text_of(child)
            if text and not _is_noise(text):
                paragraphs.append(text)
        elif tag == W + "tbl":
            tables += 1
            rows = []
            for tr in child.findall(W + "tr"):
                cells = []
                for tc in tr.findall(W + "tc"):
                    cell_text = " ".join(
                        t for t in (_text_of(p) for p in tc.iter(W + "p")) if t)
                    if cell_text:
                        cells.append(cell_text)
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                table_paragraphs.append("\n".join(rows))
        elif tag == W + "sdt":
            # 内容控件里可能有正文段落（Word 的目录常被包在 sdt 里）
            for p in child.iter(W + "p"):
                text = _text_of(p)
                if text and not _is_noise(text):
                    paragraphs.append(text)

    return paragraphs, table_paragraphs, tables


def _plain_parts(data: bytes) -> tuple:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ParseError("文本编码无法识别（尝试过 utf-8 / gbk）")

    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    return paragraphs, [], 0


def _strip_cjk_spaces(text: str) -> str:
    """去掉汉字之间因 PDF 字距产生的多余空格：「毕 业 论 文」→「毕业论文」"""
    if len(re.findall(r"[\u4e00-\u9fa5]", text)) < 2:
        return text
    return re.sub(r"(?<=[\u4e00-\u9fa5])[ \t]+(?=[\u4e00-\u9fa5])", "", text)


SECTION_WORDS = ("前言", "目录", "摘要", "附录", "致谢", "参考文献", "绪论", "结论")


def _split_leading_section(line: str) -> list:
    r"""PDF 里章节名常和正文挤在同一行：「前 言 毕业论文（设计）是…」

    只对白名单里的章节名做拆分，避免误伤「此外 我们…」这类正文。
    章节名内部可能被字距拆开（「前 言」「目 录」），所以用空白连接。
    """
    for word in SECTION_WORDS:
        pattern = r"^" + r"\s*".join(word) + r"\s+(.{10,})$"
        m = re.match(pattern, line)
        if m:
            return [word, m.group(1)]
    return [line]


def _merge_lines(lines: list) -> list:
    """PDF 提取出来是硬换行，按标点、编号和长度把小行合并成自然段"""
    def is_item(text: str) -> bool:
        return bool(re.match(r"^[一二三四五六七八九十]+[、.．]", text)) \
            or bool(re.match(r"^\d+[、.．)）]", text))

    def is_short_heading(text: str) -> bool:
        """短且没标点 = 标题/小标题，应单独成段"""
        t = text.strip()
        return len(t) <= 20 and not re.search(r"[。，、；：！？,.;:!?]", t)

    paragraphs = []
    buf = ""
    expanded = []
    for raw in lines:
        # 先按章节名拆分（依赖原始空格），再去掉汉字间多余空格
        for piece in _split_leading_section(raw.strip()):
            # 页脚页码常和正文挤在一行：「— 3 — 教育部本科…」
            piece = re.sub(r"^[—–-]\s*\d+\s*[—–-]\s*", "", piece).strip()
            piece = _strip_cjk_spaces(piece)
            if piece:
                expanded.append(piece)

    for line in expanded:
        if not line:
            if buf:
                paragraphs.append(buf)
                buf = ""
            continue

        # 称呼行（以冒号结尾且很短）单独成段
        if line.endswith("：") and len(line) <= 30:
            if buf:
                paragraphs.append(buf)
                buf = ""
            paragraphs.append(line)
            continue

        # 当前行是短标题，或上一段本身是短标题 → 断开
        if is_short_heading(line) or (buf and is_short_heading(buf)):
            if buf:
                paragraphs.append(buf)
            buf = line
            continue

        if buf and not re.search(r"[。！？：；]$", buf) and not is_item(line):
            buf += line
        else:
            if buf:
                paragraphs.append(buf)
            buf = line

    if buf:
        paragraphs.append(buf)
    return paragraphs


def parse(filename: str, data: bytes) -> dict:
    """返回正文段落、表格段落与统计信息"""
    name = filename.lower()
    suffix = "." + name.rsplit(".", 1)[-1] if "." in name else ""

    if suffix not in SUPPORTED:
        raise ParseError(f"暂不支持 {suffix or '该'} 格式，请上传 docx / pdf / txt / md")
    if len(data) > 10 * 1024 * 1024:
        raise ParseError("文件超过 10 MB")

    converted_from = ""
    if suffix == ".pdf":
        from app.pdf_text import PDFError, extract_text
        try:
            text = extract_text(data)
        except PDFError as e:
            raise ParseError(str(e)) from e
        paragraphs = _merge_lines(text.split("\n"))
        table_paragraphs, tables = [], 0
        converted_from = "pdf"
    elif suffix == ".docx":
        paragraphs, table_paragraphs, tables = _docx_parts(data)
    else:
        paragraphs, table_paragraphs, tables = _plain_parts(data)

    if not paragraphs and not table_paragraphs:
        raise ParseError("文档里没有可提取的文字（可能是扫描版或图片）")

    title = (paragraphs or table_paragraphs)[0][:60]
    body_chars = len("\n".join(paragraphs))

    return {
        "title": title,
        "paragraphs": paragraphs,
        "table_paragraphs": table_paragraphs,
        "chars": body_chars,
        "paragraph_count": len(paragraphs),
        "table_count": tables,
        "table_chars": len("\n".join(table_paragraphs)),
        "converted_from": converted_from,
    }


def clean(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
