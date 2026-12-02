# -*- coding: utf-8 -*-
"""把旧的 data/docs.json 迁移到数据库

迁移时会用新解析器重新解析 uploads/ 里的原文件，从而把正文和表格分开；
旧的 summary 会被清空（旧总结混入了表格内容），需要重新点「总结」生成。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db                                  # noqa: E402
from app.config import ROOT as PROJ_ROOT, UPLOAD_DIR  # noqa: E402
from app.docx_parser import ParseError, parse        # noqa: E402
from app.retriever import chunk_paragraphs, chunk_tables  # noqa: E402

LEGACY = PROJ_ROOT / "data" / "docs.json"


def main() -> None:
    if not LEGACY.exists():
        print("没有找到 data/docs.json，无需迁移")
        return

    data = json.loads(LEGACY.read_text(encoding="utf-8"))
    docs = data.get("docs") or []
    print(f"待迁移 {len(docs)} 份文档\n")

    ok = fail = 0
    for old in docs:
        doc_id = old["id"]
        name = old["name"]
        files = list(UPLOAD_DIR.glob(f"{doc_id}.*"))
        if not files:
            print(f"  跳过 {name[:40]}：uploads 里找不到原文件")
            fail += 1
            continue

        try:
            parsed = parse(name, files[0].read_bytes())
        except ParseError as e:
            print(f"  跳过 {name[:40]}：{e}")
            fail += 1
            continue

        body_chunks = chunk_paragraphs(parsed["paragraphs"])
        table_chunks = chunk_tables(parsed["table_paragraphs"],
                                    start_id=len(body_chunks) + 1)
        chunks = body_chunks + table_chunks

        db.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
        db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        db.execute(
            "INSERT INTO documents (id, name, title, chars, paragraph_count, "
            "table_count, chunk_count, summary, paragraphs, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (doc_id, name, parsed["title"], parsed["chars"],
             parsed["paragraph_count"], parsed["table_count"], len(chunks),
             "", json.dumps(parsed["paragraphs"], ensure_ascii=False),
             old.get("created_at") or "2026-12-02 12:00:00"))

        for c in chunks:
            db.execute(
                "INSERT INTO doc_chunks (doc_id, chunk_id, text, chars, is_table) "
                "VALUES (?,?,?,?,?)",
                (doc_id, c["id"], c["text"], c["chars"],
                 1 if c.get("is_table") else 0))

        print(f"  ok {name[:40]}")
        print(f"     正文 {parsed['paragraph_count']} 段 / {parsed['chars']} 字，"
              f"表格 {parsed['table_count']} 个（{len(table_chunks)} 块），"
              f"共 {len(chunks)} 块")
        ok += 1

    print(f"\n迁移完成：成功 {ok}，跳过 {fail}")


if __name__ == "__main__":
    main()
