# -*- coding: utf-8 -*-
"""验证总结流式：stage 进度 + delta 逐字"""
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8011"

# 首页版本
html = urllib.request.urlopen(BASE + "/", timeout=8).read().decode("utf-8")
print("首页含 v3.2-stream:", "v3.2-stream" in html)
print("首页含 summarize/stream:", "summarize/stream" in html)

docs = json.load(urllib.request.urlopen(BASE + "/api/docs", timeout=10))["docs"]
# 用短文档测（总结 2 秒左右，能看清流式）
doc = [d for d in docs if "助学金" in d["name"]][0]
print("\n测试文档:", doc["name"][:30], doc["chars"], "字")

body = json.dumps({"doc_id": doc["id"], "force": True}, ensure_ascii=False).encode("utf-8")
req = urllib.request.Request(BASE + "/api/summarize/stream", data=body,
                             headers={"Content-Type": "application/json; charset=utf-8"},
                             method="POST")

t0 = time.time()
first_delta = None
deltas = 0
text = []
stages = []

with urllib.request.urlopen(req, timeout=200) as resp:
    ct = resp.headers.get("Content-Type")
    print("Content-Type:", ct)
    for raw in resp:
        line = raw.decode("utf-8", "ignore").strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "stage":
            stages.append((round(time.time() - t0, 2), msg.get("message")))
        elif kind == "delta":
            if first_delta is None:
                first_delta = time.time() - t0
            deltas += 1
            text.append(msg["text"])
        elif kind == "done":
            print(f"done: {msg.get('tokens')} tokens, mode={msg.get('mode')}")
        elif kind == "error":
            print("error:", msg.get("message"))

print("\n阶段提示:")
for t, m in stages:
    print(f"  [{t:5.2f}s] {m}")
joined = "".join(text)
print(f"\n首个字符: {first_delta:.2f}s | 总: {time.time()-t0:.2f}s | 分块: {deltas} | 字符: {len(joined)}")
print("\n总结前 150 字:", joined[:150])
