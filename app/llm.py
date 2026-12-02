# -*- coding: utf-8 -*-
"""DeepSeek 调用（标准库 urllib 实现）"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from app.config import API_KEY, BASE_URL, MODEL


class LLMError(RuntimeError):
    pass


def chat(messages: list, temperature: float = 0.2, timeout: int = 90) -> dict:
    if not API_KEY:
        raise LLMError("未配置 DEEPSEEK_API_KEY，请检查 .env")

    payload = {"model": MODEL, "messages": messages, "temperature": temperature}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {API_KEY}"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise LLMError(f"API 返回 {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}") from e
    except urllib.error.URLError as e:
        raise LLMError(f"网络不可达: {e.reason}") from e

    if not data.get("choices"):
        raise LLMError(f"响应异常: {str(data)[:300]}")

    return {
        "content": data["choices"][0]["message"].get("content") or "",
        "usage": data.get("usage") or {},
    }


def chat_stream(messages: list, temperature: float = 0.1,
                timeout: int = 180) -> dict:
    """流式生成。

    返回 {"chunks": 生成器, "usage": 会被回填的字典}。
    调用方在消费完 chunks 之后读 usage。
    """
    if not API_KEY:
        raise LLMError("未配置 DEEPSEEK_API_KEY，请检查 .env")

    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {API_KEY}",
                 "Accept": "text/event-stream"},
        method="POST",
    )

    usage: dict = {}

    def _iter(resp):
        try:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if obj.get("usage"):
                    usage.update(obj["usage"])
                for choice in obj.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if delta:
                        yield delta
        finally:
            resp.close()

    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise LLMError(f"API 返回 {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}") from e
    except urllib.error.URLError as e:
        raise LLMError(f"网络不可达: {e.reason}") from e

    return {"chunks": _iter(resp), "usage": usage}
