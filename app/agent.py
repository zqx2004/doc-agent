# -*- coding: utf-8 -*-
"""核心逻辑：文档总结 + 基于文档的问答

总结只用正文段落（不含表格），避免评阅表、统计表这类内容混进要点；
问答两者都用，表格块会标注「来自表格」。
"""
from __future__ import annotations

import re

from app.config import (MAX_CONTEXT_CHARS, SUMMARY_BATCH_CHARS,
                        SUMMARY_MAX_CHARS, TOP_K)
from app.llm import chat, chat_stream
from app.retriever import retrieve

SUMMARY_SYSTEM = """你是公文与资料整理助手。你的任务是把文档内容压缩成可快速阅读的要点。

输出格式要求：
1. 第一行用一句话说明「这份文档是讲什么的」。
2. 然后列 3~8 条要点，每条以「· 」开头，一句话讲清一件事。
3. 保留原文中的具体信息：数字、日期、地点、部门名称、办理方式、责任人。
4. 如果正文开头交代了背景或问题起因，用一条要点体现「为什么会有这份文档」。
5. 如果文中有时间节点、硬性要求、例外情况，单独用「⚠ 关键要求」列出。
6. 只写正文里有的内容，不要补充常识、不要推测。
7. 不要总结表格、评分表、签名栏、目录等非正文内容。

语言：简体中文，不要用「本文档」「该文档」开头。"""

ASK_SYSTEM = """你是文档问答助手。你只能依据提供的文档内容回答问题。

规则：
1. 先给结论，再给依据。
2. 每个结论后面用 [片段N] 标注它来自哪一段。**引用的片段必须真的包含这句话依据的原文**：写之前回头核对一下，别把 A 片段的结论标成 B 片段。
3. 文档里没有的信息，直接回答「文档中没有提到」，并说明文档里实际有什么相关内容。
4. 不要用常识补全，不要推测。
5. 如果某段标注了「表格」，说明它来自文档中的表格，数据以此为准。
6. 如果问题省略了主语或指代前文（如「那这个呢」「还有呢」），结合「最近的对话」理解，并在回答里点明你理解的指代对象。
7. 如果问题有歧义，先按最可能的意思回答，再补一句可能的其他理解。
8. 回答用简体中文，简洁，不超过 300 字（除非用户要求详细）。"""

REWRITE_SYSTEM = """把用户的问题改写成用于检索的关键词。

要求：
1. 输出 3~6 个中文关键词或短语，用空格分隔。
2. 不要标点、不要解释、不要重复原句。
3. 保留问题里的专有名词、数字、时间。
4. 补充可能出现在文档里的同义说法。

示例：
问题「钱什么时候能到账」→ 资金 发放 时间 到账 助学金
问题「这个卡没激活怎么办」→ 社保卡 激活 人社 金融 办理"""


def _history_block(history: list | None) -> str:
    if not history:
        return ""
    lines = []
    for item in history[-4:]:
        role = "用户" if item.get("role") == "user" else "助手"
        content = (item.get("content") or "").strip().replace("\n", " ")
        if content:
            lines.append(f"{role}：{content[:200]}")
    if not lines:
        return ""
    return "最近的对话：\n" + "\n".join(lines) + "\n\n"


def rewrite_query(question: str) -> str:
    """把口语问题改写成关键词，提升 BM25 命中率（失败时退回原问题）"""
    try:
        resp = chat([
            {"role": "system", "content": REWRITE_SYSTEM},
            {"role": "user", "content": question},
        ], temperature=0, timeout=20)
        keywords = (resp["content"] or "").strip().replace("\n", " ")
        keywords = re.sub(r"[，。；、,.!?！？]", " ", keywords)
        keywords = re.sub(r"\s+", " ", keywords).strip()
        if 2 <= len(keywords) <= 120:
            return f"{question} {keywords}"
    except Exception:  # noqa: BLE001
        pass
    return question


def _fmt_chunks(chunks: list) -> str:
    parts = []
    for c in chunks:
        tag = "（表格）" if c.get("is_table") else ""
        parts.append(f"[片段{c['id']}]{tag} {c['text']}")
    return "\n\n".join(parts)


def _build_items(doc: dict) -> list:
    """短文档：正文段落编号 + 表格块编号，连续编号"""
    items = [{"id": i + 1, "text": p, "is_table": 0}
             for i, p in enumerate(doc["paragraphs"])]
    next_id = len(items)
    for c in doc.get("chunks") or []:
        if c.get("is_table"):
            next_id += 1
            items.append({"id": next_id, "text": c["text"], "is_table": 1})
    return items


def summarize(doc: dict) -> dict:
    """总结文档；只用正文，长文档走分块摘要再汇总"""
    paragraphs = doc["paragraphs"]
    full = "\n".join(paragraphs)

    if not paragraphs:
        return {"summary": "这份文档没有可总结的正文内容（可能只有表格或图片）。",
                "tokens": 0, "mode": "empty"}

    if len(full) <= SUMMARY_MAX_CHARS:
        prompt = f"文档标题：{doc['title']}\n\n正文：\n{full}\n\n请按要求总结。"
        resp = chat([
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": prompt},
        ], temperature=0.2)
        return {"summary": resp["content"].strip(),
                "tokens": resp["usage"].get("total_tokens", 0),
                "mode": "single"}

    # 长文档：正文块先合并成批次（每批 ~8000 字），再逐批摘要后汇总
    # 逐块调用 API 对几十万字的手册来说太贵，合并批次能降一个数量级
    body_chunks = [c for c in (doc.get("chunks") or []) if not c.get("is_table")]
    batches, buf, size = [], [], 0
    for c in body_chunks:
        if buf and size + c["chars"] > SUMMARY_BATCH_CHARS:
            batches.append(buf)
            buf, size = [], 0
        buf.append(c)
        size += c["chars"]
    if buf:
        batches.append(buf)

    partials = []
    used = 0
    for batch in batches:
        text = "\n\n".join(c["text"] for c in batch)
        resp = chat([
            {"role": "system", "content": "把这段文档压缩成 5 条以内要点，只保留关键信息，"
                                          "保留具体的文号、日期、数字和条款名称。"},
            {"role": "user", "content": text},
        ], temperature=0.1)
        partials.append(resp["content"].strip())
        used += resp["usage"].get("total_tokens", 0)

    merged = "\n\n".join(partials)
    resp = chat([
        {"role": "system", "content": SUMMARY_SYSTEM},
        {"role": "user", "content": f"文档标题：{doc['title']}\n\n分段摘要：\n{merged}\n\n"
                                     f"请合并成一份完整总结，去掉重复。"},
    ], temperature=0.2)
    used += resp["usage"].get("total_tokens", 0)
    return {"summary": resp["content"].strip(), "tokens": used,
            "mode": f"map-reduce({len(batches)}批)"}


def _build_messages(doc: dict, question: str, history: list | None) -> tuple:
    """检索 + 组织 prompt，返回 (messages, citations, retrieval, context_chars)"""
    paragraphs = doc["paragraphs"]
    chunks = doc.get("chunks") or []

    body_chars = len("\n".join(paragraphs))
    table_chars = sum(len(c["text"]) for c in chunks if c.get("is_table"))

    # 按「正文 + 表格」的总量判断，而不是只看正文字数：
    # 正文短但表格多的文档，只看正文会走全文分支而把表格丢掉
    if body_chars + table_chars <= MAX_CONTEXT_CHARS:
        items = _build_items(doc)
        context = "文档内容（按片段编号）：\n" + _fmt_chunks(items)
        citations = items
        retrieval = "fulltext"
    else:
        # 长文档：问题先改写成关键词再检索，提升命中率
        search_text = rewrite_query(question)
        hits = retrieve(chunks, search_text, top_k=TOP_K)
        context = "相关片段：\n" + _fmt_chunks(hits)
        citations = hits
        retrieval = "bm25+rewrite"

    user_prompt = (f"{_history_block(history)}"
                   f"{context}\n\n问题：{question}")

    messages = [
        {"role": "system", "content": ASK_SYSTEM},
        {"role": "user", "content": user_prompt},
    ]
    return messages, citations, retrieval, len(context)


def _public_citations(citations: list) -> list:
    return [
        {"id": c["id"], "text": c["text"][:300],
         "is_table": int(c.get("is_table") or 0),
         "score": c.get("score", 0)}
        for c in citations
    ]


def ask(doc: dict, question: str, history: list | None = None) -> dict:
    messages, citations, retrieval, ctx_chars = _build_messages(doc, question, history)
    resp = chat(messages, temperature=0.1)

    return {
        "answer": resp["content"].strip(),
        "citations": _public_citations(citations),
        "tokens": resp["usage"].get("total_tokens", 0),
        "context_chars": ctx_chars,
        "retrieval": retrieval,
    }


def ask_stream(doc: dict, question: str, history: list | None = None):
    """流式问答：先 yield meta（引用、检索方式），再逐段 yield delta，最后 done"""
    messages, citations, retrieval, ctx_chars = _build_messages(doc, question, history)
    stream = chat_stream(messages, temperature=0.1)

    yield "meta", {
        "citations": _public_citations(citations),
        "retrieval": retrieval,
        "context_chars": ctx_chars,
    }

    parts = []
    for delta in stream["chunks"]:
        parts.append(delta)
        yield "delta", delta

    yield "done", {
        "answer": "".join(parts),
        "tokens": (stream["usage"] or {}).get("total_tokens", 0),
    }


def summarize_stream(doc: dict):
    """流式总结：长文档会先分批摘要（带进度），最后一段流式输出"""
    paragraphs = doc["paragraphs"]
    full = "\n".join(paragraphs)

    if not paragraphs:
        yield "done", {"summary": "这份文档没有可总结的正文内容（可能只有表格或图片）。",
                       "tokens": 0, "mode": "empty"}
        return

    if len(full) <= SUMMARY_MAX_CHARS:
        yield "stage", {"message": "正在生成总结…"}
        stream = chat_stream([
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": f"文档标题：{doc['title']}\n\n正文：\n{full}\n\n请按要求总结。"},
        ], temperature=0.2)
        parts = []
        for delta in stream["chunks"]:
            parts.append(delta)
            yield "delta", delta
        yield "done", {"summary": "".join(parts).strip(),
                       "tokens": (stream["usage"] or {}).get("total_tokens", 0),
                       "mode": "single"}
        return

    # 长文档：分批摘要（这部分没法流式，但每批完成推一次进度）
    body_chunks = [c for c in (doc.get("chunks") or []) if not c.get("is_table")]
    batches, buf, size = [], [], 0
    for c in body_chunks:
        if buf and size + c["chars"] > SUMMARY_BATCH_CHARS:
            batches.append(buf)
            buf, size = [], 0
        buf.append(c)
        size += c["chars"]
    if buf:
        batches.append(buf)

    partials = []
    used = 0
    total = len(batches)
    for i, batch in enumerate(batches, 1):
        yield "stage", {"message": f"正在摘要第 {i}/{total} 批（共 {len(full)} 字）…",
                        "progress": round((i - 1) / total, 2)}
        text = "\n\n".join(c["text"] for c in batch)
        resp = chat([
            {"role": "system", "content": "把这段文档压缩成 5 条以内要点，只保留关键信息，"
                                          "保留具体的文号、日期、数字和条款名称。"},
            {"role": "user", "content": text},
        ], temperature=0.1)
        partials.append(resp["content"].strip())
        used += resp["usage"].get("total_tokens", 0)

    yield "stage", {"message": f"已摘要 {total} 批，正在合并…", "progress": 0.95}
    merged = "\n\n".join(partials)
    stream = chat_stream([
        {"role": "system", "content": SUMMARY_SYSTEM},
        {"role": "user", "content": f"文档标题：{doc['title']}\n\n分段摘要：\n{merged}\n\n"
                                     f"请合并成一份完整总结，去掉重复。"},
    ], temperature=0.2)
    parts = []
    for delta in stream["chunks"]:
        parts.append(delta)
        yield "delta", delta
    used += (stream["usage"] or {}).get("total_tokens", 0)

    yield "done", {"summary": "".join(parts).strip(), "tokens": used,
                   "mode": f"map-reduce({total}批)"}


def extract_title(text: str) -> str:
    first = text.strip().splitlines()[0] if text.strip() else ""
    return re.sub(r"^[#*\-\s]+", "", first)[:80]
