# -*- coding: utf-8 -*-
"""HTTP 全链路测试：上传 → 总结 → 问答"""
from __future__ import annotations

import base64
import json
import sys
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = "http://127.0.0.1:8010"
DOCX = Path(r"C:\Users\ASUS\Desktop\关于2026-2027学年秋季学期国家助学金发放及社保卡准备的提醒.docx")


def post(path: str, payload: dict, timeout: int = 120) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    raw = DOCX.read_bytes()
    data = base64.b64encode(raw).decode("ascii")

    print("1) 上传 ...")
    up = post("/api/upload", {"name": DOCX.name, "data": data})
    if "error" in up:
        print("   失败:", up["error"])
        return
    doc = up["doc"]
    print(f"   ok id={doc['id']} 字数={doc['chars']} 段落={doc['paragraph_count']} 块={doc['chunk_count']}")

    print("2) 总结 ...")
    s = post("/api/summarize", {"doc_id": doc["id"]})
    print("   预览:", (s.get("summary") or s.get("error", ""))[:120].replace("\n", " "))
    print(f"   mode={s.get('mode')} tokens={s.get('tokens')}")

    print("3) 问答 ...")
    for q in ["什么时候发钱？", "社保卡没激活怎么弄？", "外省农信社的卡能用吗？", "学校食堂几点开门？"]:
        a = post("/api/ask", {"doc_id": doc["id"], "question": q})
        ans = (a.get("answer") or a.get("error", "")).replace("\n", " ")
        cite_ids = [c["id"] for c in a.get("citations", [])]
        print(f"   Q: {q}")
        print(f"   A: {ans[:150]}")
        print(f"   引用可用: {cite_ids[:8]}{'...' if len(cite_ids) > 8 else ''}")

    print("4) 列表 ...")
    docs = get("/api/docs")["docs"]
    for d in docs:
        print(f"   {d['name']} | {d['chars']}字 | 总结={'有' if d['has_summary'] else '无'}")

    print("5) 详情 ...")
    detail = get(f"/api/docs/{doc['id']}")
    print(f"   片段数={len(detail['chunks'])} 首段={detail['chunks'][0]['text'][:40]}...")


if __name__ == "__main__":
    main()
