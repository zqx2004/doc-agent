# -*- coding: utf-8 -*-
"""v3 功能测试：分页搜索 / 统计 / 软删除恢复 / 日志"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = "http://127.0.0.1:8011"


def call(method, path, payload=None, timeout=180):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json; charset=utf-8"},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def main():
    print("1) 文档列表（分页字段）")
    code, d = call("GET", "/api/docs?limit=2")
    print(f"   status={code} total={d.get('total')} 返回={len(d.get('docs', []))} 条")
    ids = [x["id"] for x in d.get("docs", [])]
    names = [x["name"][:20] for x in d.get("docs", [])]

    print("\n2) 搜索")
    code, s = call("GET", "/api/docs?q=" + quote("论文"))
    print(f"   搜索「论文」→ {s.get('total')} 条: {[x['name'][:24] for x in s.get('docs', [])]}")

    print("\n3) 统计（调用前）")
    code, st = call("GET", "/api/stats")
    print(f"   今日 {st['today']['calls']} 次 / {st['today']['tokens']} tokens，累计 {st['total']['calls']} 次")

    print("\n4) 问一次，看统计是否增加")
    if ids:
        code, r = call("POST", "/api/ask", {"doc_id": ids[0], "question": "这份文档讲了什么"})
        print(f"   answer: {r.get('answer', r.get('error', ''))[:80]}")
    code, st2 = call("GET", "/api/stats")
    print(f"   今日 {st2['today']['calls']} 次 / {st2['today']['tokens']} tokens")
    print(f"   按动作: {[(x['action'], x['calls'], x['tokens']) for x in st2['by_action']]}")

    print("\n5) 软删除 + 恢复")
    if ids:
        target = ids[0]
        call("DELETE", f"/api/docs/{target}")
        _, after = call("GET", "/api/docs")
        still = any(x["id"] == target for x in after["docs"])
        _, all_docs = call("GET", "/api/docs?include_deleted=1")
        in_all = any(x["id"] == target for x in all_docs["docs"])
        print(f"   删除后普通列表可见={still}，含已删列表可见={in_all}")

        code, rr = call("POST", f"/api/docs/{target}/restore")
        _, back = call("GET", "/api/docs")
        restored = any(x["id"] == target for x in back["docs"])
        print(f"   恢复 status={code} 结果={rr} 列表可见={restored}")

    print("\n6) 日志文件")
    log = Path(r"D:\工作区\doc-agent\logs\app.log")
    if log.exists():
        lines = log.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
        print(f"   {len(lines)} 行，最后 3 行：")
        for line in lines[-3:]:
            print("   ", line[:110])
    else:
        print("   日志文件还不存在")


if __name__ == "__main__":
    main()
