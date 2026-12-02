# -*- coding: utf-8 -*-
"""切分 + 关键词检索（中文按字符 bigram）

单文档通常只有一两千字，检索只是为了给模型更精准的上下文；
文档很长时才会真正起筛选作用。
"""
from __future__ import annotations

import math
import re

from app.config import CHUNK_SIZE

STOP = set("的了和与及或是在有吗呢怎么如何什么请问一下我想这那个")


def tokens(text: str) -> list:
    t = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", (text or "").lower())
    bigrams = [t[i:i + 2] for i in range(len(t) - 1)]
    singles = [c for c in t if c not in STOP and not c.isdigit()]
    return bigrams + singles


def chunk_paragraphs(paragraphs: list, target: int | None = None) -> list:
    """按段落聚合到 target 字左右

    不做块间重叠：切分点是段落边界，重叠会把上一块整段复制进下一块，
    既浪费上下文又让引用编号重复。检索时靠 top-k 取多块即可覆盖。
    """
    target = target or CHUNK_SIZE
    chunks = []
    buf, size = [], 0
    for para in paragraphs:
        if buf and size + len(para) > target:
            chunks.append(buf)
            buf, size = [], 0
        buf.append(para)
        size += len(para)
    if buf:
        chunks.append(buf)

    return [
        {"id": i + 1, "text": "\n".join(c), "chars": sum(len(x) for x in c),
         "is_table": 0}
        for i, c in enumerate(chunks)
    ]


def chunk_tables(table_paragraphs: list, start_id: int = 1,
                 target: int = 1200) -> list:
    """每张表一块；单表过大时按行切，块标记 is_table=1"""
    chunks = []
    next_id = start_id
    for table in table_paragraphs:
        if len(table) <= target:
            chunks.append({"id": next_id, "text": table,
                           "chars": len(table), "is_table": 1})
            next_id += 1
            continue

        buf, size = [], 0
        for line in table.splitlines():
            if buf and size + len(line) > target:
                text = "\n".join(buf)
                chunks.append({"id": next_id, "text": text,
                               "chars": len(text), "is_table": 1})
                next_id += 1
                buf, size = [], 0
            buf.append(line)
            size += len(line)
        if buf:
            text = "\n".join(buf)
            chunks.append({"id": next_id, "text": text,
                           "chars": len(text), "is_table": 1})
            next_id += 1

    return chunks


class BM25:
    def __init__(self, docs: list, k1: float = 1.5, b: float = 0.75):
        self.docs = [tokens(d["text"]) for d in docs]
        self.k1, self.b = k1, b
        self.N = max(1, len(self.docs))
        self.avgdl = sum(len(d) for d in self.docs) / self.N or 1.0

        df = {}
        for d in self.docs:
            for w in set(d):
                df[w] = df.get(w, 0) + 1
        self.idf = {w: math.log(1 + (self.N - n + 0.5) / (n + 0.5))
                    for w, n in df.items()}
        self.tf = []
        for d in self.docs:
            counter = {}
            for w in d:
                counter[w] = counter.get(w, 0) + 1
            self.tf.append(counter)

    def score(self, query: str) -> list:
        q = tokens(query)
        scores = []
        for i in range(self.N):
            tf, dl = self.tf[i], len(self.docs[i]) or 1
            s = 0.0
            for w in q:
                f = tf.get(w)
                if not f:
                    continue
                s += self.idf.get(w, 0) * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            scores.append(s)
        return scores


def retrieve(chunks: list, query: str, top_k: int = 4) -> list:
    """返回 [{id, text, score}]，按分数降序"""
    if not chunks:
        return []
    bm = BM25(chunks)
    scores = bm.score(query)

    # 关键词一个都没命中时，退化为按顺序取前几块（短文档基本等于全文）
    if max(scores) <= 0:
        return [{**c, "score": 0.0} for c in chunks[:top_k]]

    order = sorted(range(len(chunks)), key=lambda i: -scores[i])[:top_k]
    return [{**chunks[i], "score": round(scores[i], 3)} for i in order]
