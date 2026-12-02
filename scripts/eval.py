# -*- coding: utf-8 -*-
"""评测脚本：跑一遍 questions.json，输出可对比的分数

判分规则（不调 LLM，可复现）：
  可答问题  —— 答案里必须出现所有 contain 关键词
  引用正确  —— 至少一个引用片段的原文里包含 cite 关键词
  拒答问题  —— 答案里出现明确的"没有/未提及"表述

用法：
  python scripts/eval.py              # 跑全部
  python scripts/eval.py --limit 10   # 先跑 10 条试水
  python scripts/eval.py --out result.json
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from app.agent import ask          # noqa: E402
from app.store import get_document  # noqa: E402

REFUSAL_MARKERS = [
    "没有提到", "未提及", "没有提及", "文档中没有", "文档未",
    "不包含", "无法从文档", "无法确定", "没有相关", "未找到",
    "没有直接", "文档里没有", "原文没有",
]


def judge(q: dict, result: dict) -> dict:
    answer = result.get("answer") or ""
    cites = result.get("citations") or []

    if q.get("refuse"):
        refused = any(m in answer for m in REFUSAL_MARKERS)
        return {"ok": refused, "kind": "refuse", "reason": "" if refused else "没有明确拒答"}

    missing = [kw for kw in q.get("contain", []) if kw not in answer]
    answer_ok = not missing

    cite_ok = True
    if q.get("cite"):
        cite_ok = any(
            any(kw in (c.get("text") or "") for kw in q["cite"])
            for c in cites
        )

    return {
        "ok": answer_ok and cite_ok,
        "kind": "answer",
        "answer_ok": answer_ok,
        "cite_ok": cite_ok,
        "reason": (f"缺关键词 {missing}" if missing else "") +
                  ("" if cite_ok else " 引用不含目标内容"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    ap.add_argument("--questions", default=str(ROOT / "eval" / "questions.json"))
    args = ap.parse_args()

    spec = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    docs = spec["docs"]
    questions = spec["questions"]
    if args.limit:
        questions = questions[:args.limit]

    cache = {}
    results = []
    t0 = time.time()

    print(f"共 {len(questions)} 条，开始评测\n")
    for i, q in enumerate(questions, 1):
        doc_id = docs[q["doc"]]
        if doc_id not in cache:
            cache[doc_id] = get_document(doc_id)
        doc = cache[doc_id]
        if not doc:
            print(f"  [{i:02d}] {q['id']} 文档不存在，跳过")
            continue

        started = time.time()
        try:
            res = ask(doc, q["q"])
        except Exception as e:  # noqa: BLE001
            print(f"  [{i:02d}] {q['id']} 调用失败: {e}")
            results.append({"id": q["id"], "ok": False, "error": str(e)})
            continue
        elapsed = time.time() - started

        verdict = judge(q, res)
        verdict.update({
            "id": q["id"],
            "question": q["q"],
            "doc": q["doc"],
            "tokens": res.get("tokens", 0),
            "secs": round(elapsed, 1),
            "answer": (res.get("answer") or "")[:160],
        })
        results.append(verdict)

        mark = "✅" if verdict["ok"] else "❌"
        print(f"  [{i:02d}] {mark} {q['id']} {q['q'][:28]:30s} "
              f"{verdict['tokens']:>5d}tok {elapsed:>4.1f}s")
        if not verdict["ok"] and verdict.get("reason"):
            print(f"        ↳ {verdict['reason']}")
            print(f"        ↳ 回答: {verdict['answer'][:100]}")

    # 汇总
    answered = [r for r in results if r.get("kind") == "answer"]
    refused = [r for r in results if r.get("kind") == "refuse"]
    ok_all = [r for r in results if r.get("ok")]
    total_secs = time.time() - t0

    def rate(items):
        return (sum(1 for r in items if r.get("ok")) / len(items) * 100) if items else 0.0

    print("\n" + "=" * 62)
    print("评测结果")
    print("=" * 62)
    print(f"  总通过率      {len(ok_all)}/{len(results)} = {rate(results):.1f}%")
    if answered:
        print(f"  可答命中率    {sum(1 for r in answered if r.get('ok'))}/{len(answered)} = {rate(answered):.1f}%")
    if refused:
        print(f"  拒答正确率    {sum(1 for r in refused if r.get('ok'))}/{len(refused)} = {rate(refused):.1f}%")
    cite_items = [r for r in results if r.get("cite_ok") is not None]
    if cite_items:
        print(f"  引用准确率    {sum(1 for r in cite_items if r.get('cite_ok'))}/{len(cite_items)} = "
              f"{sum(1 for r in cite_items if r.get('cite_ok')) / len(cite_items) * 100:.1f}%")
    tokens = [r.get("tokens", 0) for r in results if r.get("tokens")]
    secs = [r.get("secs", 0) for r in results if r.get("secs")]
    if tokens:
        print(f"  平均 tokens   {sum(tokens) / len(tokens):.0f}")
    if secs:
        print(f"  平均耗时      {sum(secs) / len(secs):.1f}s")
    print(f"  总耗时        {total_secs:.0f}s")

    failures = [r for r in results if not r.get("ok")]
    if failures:
        print(f"\n未通过 {len(failures)} 条：")
        for r in failures:
            print(f"  - {r['id']} {r.get('question', '')[:30]} | {r.get('reason') or r.get('error', '')}")

    if args.out:
        Path(args.out).write_text(
            json.dumps({"results": results,
                        "summary": {"total": len(results),
                                    "pass": len(ok_all),
                                    "rate": round(rate(results), 1)}},
                       ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\n明细已写入 {args.out}")


if __name__ == "__main__":
    main()
