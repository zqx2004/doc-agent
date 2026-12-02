# -*- coding: utf-8 -*-
"""文档库：MySQL / SQLite 持久化

表：
  documents(id, name, title, chars, paragraph_count, table_count,
            chunk_count, summary, paragraphs, created_at)
  doc_chunks(id, doc_id, chunk_id, text, chars, is_table)
"""
from __future__ import annotations

import datetime
import hashlib
import json

from app import db
from app.config import UPLOAD_DIR


# ---------------- 写入 ----------------
def add_document(name: str, parsed: dict, chunks: list, raw: bytes) -> tuple:
    """返回 (文档, 是否新建)。同一份内容重复上传时直接返回原记录。

    两种情况会覆盖已有记录：
      1. 命中的记录处于软删除状态 → 恢复
      2. 重新解析的结果与库里差异超过 5% → 说明解析器升级了，更新内容
         （否则解析器修好后，老文件永远停在旧结果上）
    """
    doc_id = hashlib.md5(raw).hexdigest()[:10]

    existing = get_document(doc_id)
    if existing:
        if existing.get("deleted_at"):
            db.execute("UPDATE documents SET deleted_at = NULL WHERE id = ?", (doc_id,))
            existing["deleted_at"] = None

        old_chars = int(existing.get("chars") or 0)
        new_chars = int(parsed.get("chars") or 0)
        if abs(old_chars - new_chars) > max(10, new_chars * 0.05):
            update_document_content(doc_id, parsed, chunks)
            fresh = get_document(doc_id)
            return _public(fresh), False

        return _public(existing), False

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ".txt"
    (UPLOAD_DIR / f"{doc_id}{suffix}").write_bytes(raw)

    created = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    db.execute(
        "INSERT INTO documents (id, name, title, chars, paragraph_count, "
        "table_count, chunk_count, summary, paragraphs, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (doc_id, name, parsed["title"], parsed["chars"],
         parsed["paragraph_count"], parsed["table_count"], len(chunks),
         "", json.dumps(parsed["paragraphs"], ensure_ascii=False), created))

    for c in chunks:
        db.execute(
            "INSERT INTO doc_chunks (doc_id, chunk_id, text, chars, is_table) "
            "VALUES (?,?,?,?,?)",
            (doc_id, c["id"], c["text"], c["chars"], 1 if c.get("is_table") else 0))

    doc = get_document(doc_id)
    return _public(doc), True


# ---------------- 读取 ----------------
def list_documents(q: str = "", offset: int = 0, limit: int = 50,
                   include_deleted: bool = False) -> dict:
    where, params = [], []
    if not include_deleted:
        where.append("deleted_at IS NULL")
    if q.strip():
        where.append("(name LIKE ? OR title LIKE ?)")
        params += [f"%{q.strip()}%", f"%{q.strip()}%"]

    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total_rows = db.query("SELECT COUNT(*) AS n FROM documents" + clause, tuple(params))
    total = int(total_rows[0]["n"] or 0)

    rows = db.query(
        "SELECT id, name, title, chars, paragraph_count, table_count, "
        "chunk_count, summary, summary_stale, created_at, deleted_at FROM documents" + clause +
        " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (int(limit), int(offset)))

    return {
        "docs": [_public(r, with_summary=True) for r in rows],
        "total": total,
        "offset": int(offset),
        "limit": int(limit),
    }


def get_document(doc_id: str) -> dict | None:
    rows = db.query(
        "SELECT id, name, title, chars, paragraph_count, table_count, "
        "chunk_count, summary, summary_stale, paragraphs, created_at, deleted_at "
        "FROM documents WHERE id = ?", (doc_id,))
    if not rows:
        return None

    doc = rows[0]
    try:
        doc["paragraphs"] = json.loads(doc.get("paragraphs") or "[]")
    except (json.JSONDecodeError, TypeError):
        doc["paragraphs"] = []

    chunks = db.query(
        "SELECT chunk_id, text, chars, is_table FROM doc_chunks "
        "WHERE doc_id = ? ORDER BY chunk_id", (doc_id,))
    doc["chunks"] = [
        {"id": int(c["chunk_id"]), "text": c["text"],
         "chars": int(c["chars"] or 0), "is_table": int(c["is_table"] or 0)}
        for c in chunks
    ]
    return doc


def save_summary(doc_id: str, summary: str) -> None:
    db.execute("UPDATE documents SET summary = ?, summary_stale = 0 WHERE id = ?",
               (summary, doc_id))


def update_document_content(doc_id: str, parsed: dict, chunks: list) -> None:
    """解析器升级后重新解析：覆盖正文、表格统计与切片。

    旧总结不删，只标 summary_stale=1——用户重传后不该突然发现总结没了，
    界面上提示「内容已更新，建议重新总结」即可。
    """
    db.execute(
        "UPDATE documents SET title = ?, chars = ?, paragraph_count = ?, "
        "table_count = ?, chunk_count = ?, summary_stale = 1, paragraphs = ? "
        "WHERE id = ?",
        (parsed["title"], parsed["chars"], parsed["paragraph_count"],
         parsed["table_count"], len(chunks),
         json.dumps(parsed["paragraphs"], ensure_ascii=False), doc_id))

    db.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
    for c in chunks:
        db.execute(
            "INSERT INTO doc_chunks (doc_id, chunk_id, text, chars, is_table) "
            "VALUES (?,?,?,?,?)",
            (doc_id, c["id"], c["text"], c["chars"], 1 if c.get("is_table") else 0))


def delete_document(doc_id: str) -> bool:
    """软删除：只标记 deleted_at，原文件和切片都保留，可恢复"""
    rows = db.query("SELECT id FROM documents WHERE id = ?", (doc_id,))
    if not rows:
        return False
    db.execute("UPDATE documents SET deleted_at = ? WHERE id = ?",
               (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), doc_id))
    return True


def restore_document(doc_id: str) -> bool:
    rows = db.query("SELECT id FROM documents WHERE id = ?", (doc_id,))
    if not rows:
        return False
    db.execute("UPDATE documents SET deleted_at = NULL WHERE id = ?", (doc_id,))
    return True


def purge_document(doc_id: str) -> bool:
    """彻底删除：连切片和原文件一起清掉"""
    rows = db.query("SELECT id FROM documents WHERE id = ?", (doc_id,))
    if not rows:
        return False
    db.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    for p in UPLOAD_DIR.glob(f"{doc_id}.*"):
        try:
            p.unlink()
        except OSError:
            pass
    return True


def _public(doc: dict, with_summary: bool = True) -> dict:
    out = {
        "id": doc["id"],
        "name": doc["name"],
        "title": doc.get("title") or "",
        "chars": int(doc.get("chars") or 0),
        "paragraph_count": int(doc.get("paragraph_count") or 0),
        "table_count": int(doc.get("table_count") or 0),
        "chunk_count": int(doc.get("chunk_count") or 0),
        "created_at": doc.get("created_at"),
    }
    if with_summary:
        summary = doc.get("summary") or ""
        out["has_summary"] = bool(summary)
        out["summary"] = summary
        out["summary_stale"] = bool(int(doc.get("summary_stale") or 0))
    out["deleted"] = bool(doc.get("deleted_at"))
    return out
