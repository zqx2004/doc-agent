# -*- coding: utf-8 -*-
"""用量记录：每次总结/问答写一条，用于统计 token 成本"""
from __future__ import annotations

import datetime

from app import db


def log_usage(doc_id: str, action: str, tokens: int, elapsed_ms: int,
              ok: bool = True, detail: str = "") -> None:
    try:
        db.execute(
            "INSERT INTO usage_log (doc_id, action, tokens, elapsed_ms, ok, detail, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (doc_id, action, int(tokens or 0), int(elapsed_ms or 0),
             1 if ok else 0, (detail or "")[:480],
             datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    except Exception:  # noqa: BLE001
        pass  # 统计失败不影响主流程


def cleanup(days: int = 90) -> int:
    """删除 N 天前的用量记录，返回删掉的条数"""
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    before = db.query("SELECT COUNT(*) AS n FROM usage_log")[0]["n"]
    db.execute("DELETE FROM usage_log WHERE created_at < ?", (cutoff,))
    after = db.query("SELECT COUNT(*) AS n FROM usage_log")[0]["n"]
    return int(before or 0) - int(after or 0)


def stats(days: int = 7) -> dict:
    today = datetime.date.today().isoformat()
    rows = db.query(
        "SELECT action, COUNT(*) AS calls, SUM(tokens) AS tokens, "
        "AVG(elapsed_ms) AS avg_ms FROM usage_log GROUP BY action")
    by_action = [
        {"action": r["action"],
         "calls": int(r["calls"] or 0),
         "tokens": int(r["tokens"] or 0),
         "avg_ms": int(float(r["avg_ms"] or 0))}
        for r in rows
    ]

    today_rows = db.query(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(tokens),0) AS tokens "
        "FROM usage_log WHERE created_at >= ?", (today,))
    today_calls = int(today_rows[0]["calls"] or 0)
    today_tokens = int(today_rows[0]["tokens"] or 0)

    all_rows = db.query(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(tokens),0) AS tokens FROM usage_log")
    total_calls = int(all_rows[0]["calls"] or 0)
    total_tokens = int(all_rows[0]["tokens"] or 0)

    return {
        "today": {"calls": today_calls, "tokens": today_tokens},
        "total": {"calls": total_calls, "tokens": total_tokens},
        "by_action": by_action,
    }
