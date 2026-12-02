# -*- coding: utf-8 -*-
"""PDF 文本提取（零依赖，标准库实现）

只做「文本层」提取，适用于 Word / LibreOffice 等导出的文本型 PDF：
  1. 暴力扫描所有 `N 0 obj ... endobj`，建立对象表
  2. 找 /Type /Page，按页取 /Contents 流（FlateDecode 解压）
  3. 每页解 /Resources /Font，读每个字体的 /ToUnicode CMap（bfchar / bfrange）
  4. 解析内容流的 Tf / Tj / TJ / Td / TD / T*，按字体映射还原字符

不支持：扫描件（无文本层）、加密 PDF、复杂排版（表格会退化成文本行）。
"""
from __future__ import annotations

import re
import zlib

OBJ_RE = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj", re.S)
STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
PAGE_RE = re.compile(rb"/Type\s*/Page\b")
FONT_RES_RE = re.compile(rb"/Font\s*<<(.*?)>>", re.S)
FONT_REF_RE = re.compile(rb"/([A-Za-z0-9]+)\s+(\d+)\s+0\s+R")
TOUNICODE_RE = re.compile(rb"/ToUnicode\s+(\d+)\s+0\s+R")
CONTENTS_RE = re.compile(rb"/Contents\s*(\[\s*(?:\d+\s+0\s+R\s*)+\]|\d+\s+0\s+R)")

TEXT_TOKEN = re.compile(
    rb"/([A-Za-z0-9]+)\s+[-\d.]+\s+Tf"            # 1 字体名
    rb"|\(((?:\\.|[^\\()])*)\)\s*Tj"              # 2 字面串
    rb"|<([0-9A-Fa-f\s]+)>\s*Tj"                 # 3 十六进制串
    rb"|\[((?:[^\]\\]|\\.)*)\]\s*TJ"             # 4 数组
    rb"|([-\d.]+)\s+([-\d.]+)\s+(Td|TD)"         # 5,6 位移量 7 操作符
    rb"|(T\*|ET|BT)"                             # 8 块标记
)

HEX_TOKEN = re.compile(rb"<([0-9A-Fa-f\s]+)>|\(((?:\\.|[^\\()])*)\)")


class PDFError(RuntimeError):
    pass


def _objects(data: bytes) -> dict:
    table = {}
    for m in OBJ_RE.finditer(data):
        table[int(m.group(1))] = m.group(3)
    return table


def _stream_of(obj: bytes) -> bytes | None:
    m = STREAM_RE.search(obj)
    if not m:
        return None
    raw = m.group(1)
    try:
        return zlib.decompress(raw)
    except zlib.error:
        return raw  # 未压缩


def _parse_cmap(cmap: bytes) -> tuple:
    """解析 ToUnicode CMap

    返回 (mapping: {code:int -> 字符}, code_bytes: 每个字符占几个字节)
    中文 PDF 多用 Identity-H，code 是 2 字节；简单字体是 1 字节。
    字节宽度从 begincodespacerange 的写法推断：<00> 是 1 字节，<0000> 是 2 字节。
    """
    mapping = {}

    code_bytes = 1
    space = re.search(rb"begincodespacerange(.*?)endcodespacerange", cmap, re.S)
    if space:
        hexes = re.findall(rb"<([0-9A-Fa-f]+)>", space.group(1))
        if hexes:
            code_bytes = max(1, len(hexes[0]) // 2)

    for block in re.finditer(rb"beginbfchar(.*?)endbfchar", cmap, re.S):
        for pair in re.finditer(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block.group(1)):
            code = int(pair.group(1), 16)
            try:
                mapping[code] = bytes.fromhex(pair.group(2).decode()).decode(
                    "utf-16-be", "ignore")
            except ValueError:
                continue

    for block in re.finditer(rb"beginbfrange(.*?)endbfrange", cmap, re.S):
        body = block.group(1)
        for m in re.finditer(
                rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*"
                rb"(?:<([0-9A-Fa-f]+)>|\[(.*?)\])", body, re.S):
            lo = int(m.group(1), 16)
            hi = int(m.group(2), 16)
            if hi < lo or hi - lo > 4096:
                continue
            if m.group(3):
                base = bytes.fromhex(m.group(3).decode())
                start = int.from_bytes(base, "big")
                width = max(1, len(base))
                for offset, code in enumerate(range(lo, hi + 1)):
                    value = (start + offset).to_bytes(width, "big")
                    mapping[code] = value.decode("utf-16-be", "ignore")
            elif m.group(4):
                items = re.findall(rb"<([0-9A-Fa-f]+)>", m.group(4))
                for offset, item in enumerate(items):
                    try:
                        mapping[lo + offset] = bytes.fromhex(
                            item.decode()).decode("utf-16-be", "ignore")
                    except ValueError:
                        continue

    return mapping, code_bytes


def _deref(objects: dict, value: bytes) -> bytes:
    """如果 value 是 `N 0 R` 引用则取出对应对象，否则原样返回"""
    m = re.fullmatch(rb"\s*(\d+)\s+0\s+R\s*", value or b"")
    if m:
        return objects.get(int(m.group(1)), b"")
    return value or b""


def _balanced_dict(text: bytes, start: int) -> bytes:
    """从 start（指向 '<<'）开始，配平嵌套的 << >> 并返回整个字典"""
    depth = 0
    i = start
    size = len(text)
    while i < size - 1:
        pair = text[i:i + 2]
        if pair == b"<<":
            depth += 1
            i += 2
            continue
        if pair == b">>":
            depth -= 1
            i += 2
            if depth == 0:
                return text[start:i]
            continue
        i += 1
    return text[start:]


def _font_maps(page: bytes, objects: dict) -> dict:
    """字体名 → {"map": 码表, "bytes": 字符字节宽度}"""
    # /Resources 可能是内联字典（且嵌套 ExtGState/Font/XObject），也可能是指向对象的引用。
    # 不能用非贪婪 <<.*?>> —— 会停在第一个内层 >> 上，把 /Font 漏掉。
    res = b""
    res_ref = re.search(rb"/Resources\s+(\d+)\s+0\s+R", page)
    if res_ref:
        res = objects.get(int(res_ref.group(1)), b"")
    else:
        start = page.find(b"/Resources")
        if start >= 0:
            brace = page.find(b"<<", start)
            if brace >= 0:
                res = _balanced_dict(page, brace)

    # /Font 有三种写法：内联字典、对象引用（/Font 28 0 R）、嵌在更深的字典里
    font_dict = b""
    inline = FONT_RES_RE.search(res)
    if inline:
        font_dict = inline.group(1)
    else:
        ref = re.search(rb"/Font\s+(\d+)\s+0\s+R", res)
        if ref:
            raw = _deref(objects, b"%d 0 R" % int(ref.group(1)))
            brace = raw.find(b"<<")
            font_dict = (_balanced_dict(raw, brace)[2:-2]
                         if brace >= 0 else raw)
        else:
            fstart = res.find(b"/Font")
            if fstart >= 0:
                fbrace = res.find(b"<<", fstart)
                if fbrace >= 0:
                    font_dict = _balanced_dict(res, fbrace)[2:-2]

    if not font_dict:
        return {}

    maps = {}
    for name, num in FONT_REF_RE.findall(font_dict):
        font_obj = objects.get(int(num), b"")
        tu = TOUNICODE_RE.search(font_obj)
        if not tu:
            maps[name.decode()] = {"map": {}, "bytes": 1}
            continue
        cmap_stream = _stream_of(objects.get(int(tu.group(1)), b""))
        if cmap_stream:
            mapping, width = _parse_cmap(cmap_stream)
            maps[name.decode()] = {"map": mapping, "bytes": width}
        else:
            maps[name.decode()] = {"map": {}, "bytes": 1}
    return maps


def _decode_literal(raw: bytes) -> bytes:
    """还原 PDF 字面串里的转义"""
    out = bytearray()
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == 0x5C and i + 1 < len(raw):      # 反斜杠
            nxt = raw[i + 1]
            mapping = {0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12,
                       0x28: 40, 0x29: 41, 0x5C: 92}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if 0x30 <= nxt <= 0x37:              # 八进制
                oct_digits = bytes([nxt])
                j = i + 2
                while j < len(raw) and len(oct_digits) < 3 and 0x30 <= raw[j] <= 0x37:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            i += 2
            continue
        out.append(ch)
        i += 1
    return bytes(out)


def _decode_text(raw: bytes, font: dict) -> str:
    """按字体的字节宽度切分 code，再查 ToUnicode 映射"""
    mapping = font.get("map") or {}
    width = max(1, int(font.get("bytes") or 1))

    if not mapping:
        # 没有 ToUnicode：单字节字体退回 Latin-1（西文还能读）；
        # 双字节（Identity-H）没有映射必然乱码，直接丢弃更干净
        return raw.decode("latin-1", "ignore") if width == 1 else ""

    chars = []
    for i in range(0, len(raw) - width + 1, width):
        code = int.from_bytes(raw[i:i + width], "big")
        ch = mapping.get(code)
        if ch is not None:
            chars.append(ch)
    return "".join(chars)


def _hex_bytes(raw: bytes) -> bytes:
    cleaned = re.sub(rb"\s+", b"", raw)
    if len(cleaned) % 2:
        cleaned += b"0"
    try:
        return bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return b""


def _page_text(content: bytes, fonts: dict) -> str:
    """按字体码表还原文字；用 Td 的纵向位移判断是否换行

    BT 会重置文本矩阵，所以 BT 之后第一个 Td 是绝对定位，之后的 Td 才是相对位移。
    同一行内的多个 BT 块（中英文混排常见）y 相同，不会误换行。
    """
    cur = {"map": {}, "bytes": 1}
    buf = []
    y = 0.0
    last_y = None
    reset = True

    def need_space(prev: str, nxt: str) -> bool:
        """同一行内是否需要补空格

        PDF 里英文单词常常逐字符定位（'j' 'a' 'v' 'a'），如果按「相邻字母
        就补空格」会得到 'j a v a'。这里只在两侧都是 ASCII 且前一个字符
        已经以空格结尾时才不补——实际交给原文里的空格字符处理，
        宁可偶尔粘连也不要逐字母拆开。
        """
        return False

    def flush_line_break():
        nonlocal last_y
        if last_y is None:
            last_y = y
            return
        if abs(y - last_y) > 3:
            buf.append("\n")
        last_y = y

    def append_text(piece: str):
        if not piece:
            return
        if buf and not buf[-1].endswith("\n") and need_space(buf[-1], piece):
            buf.append(" ")
        buf.append(piece)

    for m in TEXT_TOKEN.finditer(content):
        if m.group(1):
            cur = fonts.get(m.group(1).decode(), {"map": {}, "bytes": 1})
        elif m.group(2) is not None:
            flush_line_break()
            append_text(_decode_text(_decode_literal(m.group(2)), cur))
        elif m.group(3) is not None:
            flush_line_break()
            append_text(_decode_text(_hex_bytes(m.group(3)), cur))
        elif m.group(4) is not None:
            flush_line_break()
            for item in HEX_TOKEN.finditer(m.group(4)):
                if item.group(1) is not None:
                    append_text(_decode_text(_hex_bytes(item.group(1)), cur))
                else:
                    append_text(_decode_text(_decode_literal(item.group(2)), cur))
        elif m.group(7):
            try:
                ty = float(m.group(6))
            except ValueError:
                ty = 0.0
            if reset:
                y = ty
                reset = False
            else:
                y += ty
        elif m.group(8) == b"T*":
            y -= 12
            buf.append("\n")
        elif m.group(8) == b"BT":
            reset = True

    text = "".join(buf)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_text(data: bytes) -> str:
    if b"/Encrypt" in data:
        raise PDFError("PDF 已加密，无法提取文字")

    objects = _objects(data)
    if not objects:
        raise PDFError("PDF 结构无法识别")

    page_nums = [num for num, obj in objects.items() if PAGE_RE.search(obj)]
    if not page_nums:
        raise PDFError("PDF 里没有找到页面")

    pieces = []
    for num in sorted(page_nums):
        page = objects[num]
        fonts = _font_maps(page, objects)

        contents = CONTENTS_RE.search(page)
        if not contents:
            continue

        stream_nums = [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", contents.group(1))]
        for sn in stream_nums:
            content = _stream_of(objects.get(sn, b""))
            if content:
                piece = _page_text(content, fonts)
                if piece:
                    pieces.append(piece)

    text = "\n".join(pieces).strip()
    if not text:
        raise PDFError("PDF 里没有文本层（可能是扫描件，需要 OCR）")
    return text
