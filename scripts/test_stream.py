# -*- coding: utf-8 -*-
"""流式输出测试：观察分块到达的时间点"""
import json
import sys
import time
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = "http://127.0.0.1:8011"


def main():
    docs = json.load(urllib.request.urlopen(BASE + "/api/docs", timeout=10))["docs"]
    doc = [d for d in docs if "工作手册" in d["name"]][0]

    body = json.dumps({"doc_id": doc["id"], "question": "查重率要求是多少？"},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/ask/stream", data=body,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")

    t0 = time.time()
    first_delta_at = None
    deltas = 0
    text = []
    meta = None
    tokens = 0

    with urllib.request.urlopen(req, timeout=180) as resp:
        print("HTTP", resp.status, "| Content-Type:", resp.headers.get("Content-Type"))
        for raw in resp:
            line = raw.decode("utf-8", "ignore").strip()
            if not line:
                continue
            msg = json.loads(line)
            kind = msg.get("type")
            if kind == "meta":
                meta = msg
                print(f"  [{time.time()-t0:5.2f}s] meta: {len(msg['citations'])} 条引用, "
                      f"retrieval={msg['retrieval']}")
            elif kind == "delta":
                if first_delta_at is None:
                    first_delta_at = time.time() - t0
                deltas += 1
                text.append(msg["text"])
            elif kind == "done":
                tokens = msg.get("tokens", 0)
                print(f"  [{time.time()-t0:5.2f}s] done: {tokens} tokens")
            elif kind == "error":
                print("  error:", msg.get("message"))

    total = time.time() - t0
    print(f"\n首个字符: {first_delta_at:.2f}s | 总耗时: {total:.2f}s | "
          f"分块数: {deltas} | 字符数: {len(''.join(text))}")
    print("\n回答:", "".join(text)[:200])


if __name__ == "__main__":
    main()
