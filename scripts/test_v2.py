# -*- coding: utf-8 -*-
"""v2 功能测试：PDF 上传 / 去重 / 多轮 / 查询改写"""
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

BASE = "http://127.0.0.1:8011"
PDF = Path(r"D:\工作区\test-notice.pdf")


def post(path, payload, timeout=180):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    raw = PDF.read_bytes()
    b64 = base64.b64encode(raw).decode()

    print("1) 上传 PDF")
    up = post("/api/upload", {"name": PDF.name, "data": b64})
    if "error" in up:
        print("   失败:", up["error"])
        return
    doc = up["doc"]
    print(f"   created={up['created']} | {doc['paragraph_count']}段 {doc['chars']}字 | {up['message']}")

    print("\n2) 重复上传同一文件（应去重）")
    up2 = post("/api/upload", {"name": "rename.pdf", "data": b64})
    print(f"   created={up2['created']} | id相同={up2['doc']['id'] == doc['id']} | {up2['message']}")

    print("\n3) 总结（force 重生成）")
    s = post("/api/summarize", {"doc_id": doc["id"], "force": True})
    print("   " + (s.get("summary") or s.get("error", ""))[:160].replace("\n", " "))

    print("\n4) 多轮对话")
    history = []
    for q in ["什么时候发钱？", "那社保卡没激活怎么办？"]:
        r = post("/api/ask", {"doc_id": doc["id"], "question": q, "history": history})
        print(f"   Q: {q}")
        print(f"   A: {r['answer'][:150].replace(chr(10), ' ')}")
        print(f"      retrieval={r.get('retrieval')} tokens={r['tokens']}")
        history.append({"role": "user", "content": q})
        history.append({"role": "assistant", "content": r["answer"]})

    print("\n5) 长文档查询改写（论文）")
    docs = get("/api/docs")["docs"]
    paper = [d for d in docs if "课程论文" in d["name"]][0]
    for q in ["他们最后部署的是哪个模型？", "这个东西准不准？"]:
        r = post("/api/ask", {"doc_id": paper["id"], "question": q})
        print(f"   Q: {q}")
        print(f"   A: {r['answer'][:130].replace(chr(10), ' ')}")
        print(f"      retrieval={r.get('retrieval')} tokens={r['tokens']}")

    print("\n6) 文档列表")
    for d in get("/api/docs")["docs"]:
        print(f"   {d['name'][:36]} | {d['chars']}字 | 表{d['table_count']} | 总结={'有' if d['has_summary'] else '无'}")


if __name__ == "__main__":
    main()
