# -*- coding: utf-8 -*-
"""端到端自测：解析 → 总结 → 问答（用真实 docx）"""
from __future__ import annotations

import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent import ask, summarize        # noqa: E402
from app.docx_parser import parse           # noqa: E402
from app.retriever import chunk_paragraphs  # noqa: E402

DOCX = Path(r"C:\Users\ASUS\Desktop\关于2026-2027学年秋季学期国家助学金发放及社保卡准备的提醒.docx")


def main() -> None:
    raw = DOCX.read_bytes()
    parsed = parse(DOCX.name, raw)
    chunks = chunk_paragraphs(parsed["paragraphs"])

    print("=== 解析 ===")
    print("段落:", parsed["paragraph_count"], "字数:", parsed["chars"], "块:", len(chunks))
    print("标题:", parsed["title"][:50])
    for c in chunks:
        print(f"  片段{c['id']}: {c['chars']} 字 | {c['text'][:50]}...")

    doc = {
        "id": "test", "name": DOCX.name, "title": parsed["title"],
        "paragraphs": parsed["paragraphs"], "chunks": chunks,
    }

    print("\n=== 总结 ===")
    s = summarize(doc)
    print(s["summary"])
    print(f"[mode={s['mode']} tokens={s['tokens']}]")

    questions = [
        "什么时候发钱？",
        "社保卡没激活怎么办？",
        "我在外省办的农信社卡能用吗？",
        "截止时间是几号？",
        "学校食堂几点开门？",
    ]
    print("\n=== 问答 ===")
    for q in questions:
        r = ask(doc, q)
        print(f"\nQ: {q}")
        print(f"A: {r['answer']}")
        print(f"   cites={[c['id'] for c in r['citations']]} tokens={r['tokens']}")


if __name__ == "__main__":
    main()
