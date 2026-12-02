# -*- coding: utf-8 -*-
"""不发 HTTP，直接测 add_document 的「解析器升级自动覆盖」逻辑"""
import sys
from pathlib import Path

sys.path.insert(0, r"D:\工作区\doc-agent")
sys.stdout.reconfigure(encoding="utf-8")

from app import db
from app.docx_parser import parse
from app.retriever import chunk_paragraphs, chunk_tables
from app.store import add_document, get_document

PDF = r"C:\Users\ASUS\Desktop\JAVA工程师-张其先-计科2306-2023500129.pdf"
raw = Path(PDF).read_bytes()
parsed = parse("简历.pdf", raw)
chunks = chunk_paragraphs(parsed["paragraphs"]) + \
    chunk_tables(parsed["table_paragraphs"], start_id=len(parsed["paragraphs"]) + 1)

print("新解析结果: %d 段 / %d 字" % (parsed["paragraph_count"], parsed["chars"]))

# 看看库里现在的记录
doc_id = __import__("hashlib").md5(raw).hexdigest()[:10]
before = get_document(doc_id)
if before:
    print("库里现状  : %s 段 / %s 字" % (before["paragraph_count"], before["chars"]))
else:
    print("库里还没有这条记录")

doc, created = add_document("JAVA工程师-张其先-计科2306-2023500129.pdf", parsed, chunks, raw)
print("add_document: created=%s" % created)

after = get_document(doc_id)
print("调用后    : %d 段 / %d 字" % (after["paragraph_count"], after["chars"]))
print("前 120 字 :", after["paragraphs"][0][:120] if after["paragraphs"] else "")
print("总结已清空:", not (after.get("summary") or "").strip())
