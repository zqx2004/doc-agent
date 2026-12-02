# -*- coding: utf-8 -*-
"""HTTP 服务（标准库 ThreadingHTTPServer）

接口：
  POST   /api/upload                 {"name": "a.pdf", "data": "<base64>"}
  POST   /api/summarize              {"doc_id": "...", "force": true}
  POST   /api/ask                    {"doc_id": "...", "question": "...", "history": [...]}
  GET    /api/docs?q=&offset=&limit= 文档列表（分页 + 搜索）
  GET    /api/docs/{id}              详情（含切片）
  DELETE /api/docs/{id}[?purge=1]    软删除 / 彻底删除
  POST   /api/docs/{id}/restore      恢复软删除
  GET    /api/stats                  用量统计
"""
from __future__ import annotations

import base64
import binascii
import json
import sys
import time
import traceback
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent import ask, ask_stream, summarize, summarize_stream  # noqa: E402
from app.config import (MAX_FILE_MB, PORT, STATIC_DIR,    # noqa: E402
                        UPLOAD_DIR, USAGE_RETENTION_DAYS)
from app.docx_parser import ParseError, parse              # noqa: E402
from app.logging_setup import get_logger                   # noqa: E402
from app.retriever import chunk_paragraphs, chunk_tables   # noqa: E402
from app.store import (add_document, delete_document,      # noqa: E402
                       get_document, list_documents, purge_document,
                       restore_document, save_summary,
                       update_document_content)
from app.usage import cleanup, log_usage, stats             # noqa: E402

HOST = "127.0.0.1"
LOG = get_logger()

_locks = defaultdict(Lock)
_locks_guard = Lock()


def _doc_lock(doc_id: str) -> Lock:
    with _locks_guard:
        return _locks[doc_id]


class Handler(BaseHTTPRequestHandler):
    server_version = "DocAgent/3.1"
    protocol_version = "HTTP/1.1"

    # ---------- 基础 ----------
    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, content_type: str) -> None:
        if not path.exists() or not path.is_file():
            self._json({"error": "not found"}, 404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        # 静态页禁用缓存，避免改了前端还要用户手动强刷
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "ignore")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}

    def log_message(self, fmt, *args):
        return

    def _query(self) -> dict:
        return parse_qs(urlparse(self.path).query)

    # ---------- 流式响应（NDJSON over HTTP/1.1 chunked）----------
    def _stream_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _stream_write(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        self.wfile.write(b"%x\r\n" % len(data))
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    def _stream_end(self) -> None:
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 路由 ----------
    def do_GET(self):
        path = urlparse(self.path).path
        started = time.time()

        if path in ("/", "/index.html"):
            self._file(STATIC_DIR / "index.html", "text/html")
            return

        if path.startswith("/static/"):
            name = path[len("/static/"):]
            target = (STATIC_DIR / name).resolve()
            if STATIC_DIR.resolve() not in target.parents:
                self._json({"error": "forbidden"}, 403)
                return
            suffix = target.suffix.lower()
            ctype = {".css": "text/css", ".js": "application/javascript",
                     ".png": "image/png", ".jpg": "image/jpeg",
                     ".svg": "image/svg+xml"}.get(suffix, "text/plain")
            self._file(target, ctype)
            return

        if path == "/api/docs":
            q = self._query()
            try:
                offset = max(0, int(q.get("offset", ["0"])[0]))
                limit = min(200, max(1, int(q.get("limit", ["50"])[0])))
            except ValueError:
                offset, limit = 0, 50
            include_deleted = q.get("include_deleted", ["0"])[0] == "1"
            keyword = q.get("q", [""])[0]
            result = list_documents(keyword, offset, limit, include_deleted)
            self._json(result)
            return

        if path == "/api/stats":
            self._json(stats())
            return

        if path.startswith("/api/docs/"):
            doc_id = path[len("/api/docs/"):].split("/")[0]
            doc = get_document(doc_id)
            if not doc:
                self._json({"error": "文档不存在"}, 404)
                return
            self._json({
                "id": doc["id"], "name": doc["name"], "title": doc["title"],
                "chars": doc["chars"], "chunks": doc["chunks"],
                "deleted": bool(doc.get("deleted_at")),
            })
            return

        if path == "/api/health":
            self._json({"ok": True})
            return

        self._json({"error": "not found"}, 404)
        LOG.info("GET %s 404 %.0fms", path, (time.time() - started) * 1000)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if not path.startswith("/api/docs/"):
            self._json({"error": "not found"}, 404)
            return

        rest = path[len("/api/docs/"):]
        doc_id = rest.split("/")[0]
        purge = self._query().get("purge", ["0"])[0] == "1"

        if purge:
            ok = purge_document(doc_id)
            LOG.info("purge doc=%s ok=%s", doc_id, ok)
        else:
            ok = delete_document(doc_id)
            LOG.info("delete(soft) doc=%s ok=%s", doc_id, ok)

        self._json({"ok": ok, "purged": purge})

    def do_POST(self):
        path = urlparse(self.path).path
        started = time.time()
        try:
            if path == "/api/upload":
                self._upload()
            elif path == "/api/summarize":
                self._summarize(started)
            elif path == "/api/summarize/stream":
                self._summarize_stream(started)
            elif path == "/api/ask":
                self._ask(started)
            elif path == "/api/ask/stream":
                self._ask_stream(started)
            elif path.startswith("/api/docs/") and path.endswith("/restore"):
                doc_id = path[len("/api/docs/"):-len("/restore")].strip("/")
                ok = restore_document(doc_id)
                LOG.info("restore doc=%s ok=%s", doc_id, ok)
                self._json({"ok": ok})
            elif path.startswith("/api/docs/") and path.endswith("/reparse"):
                self._reparse(path)
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            LOG.error("POST %s 失败: %s", path, e)
            traceback.print_exc()
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    # ---------- 业务 ----------
    def _reparse(self, path: str):
        """用当前解析器重新解析原文件（解析器升级后刷新历史文档）"""
        doc_id = path[len("/api/docs/"):-len("/reparse")].strip("/")
        doc = get_document(doc_id)
        if not doc:
            self._json({"error": "文档不存在"}, 404)
            return

        files = list(UPLOAD_DIR.glob(f"{doc_id}.*"))
        if not files:
            self._json({"error": "原文件已不在 uploads 目录，无法重新解析"}, 404)
            return

        raw = files[0].read_bytes()
        try:
            parsed = parse(files[0].name, raw)
        except ParseError as e:
            LOG.warning("reparse 失败 doc=%s: %s", doc_id, e)
            self._json({"error": str(e)}, 400)
            return

        body_chunks = chunk_paragraphs(parsed["paragraphs"])
        table_chunks = chunk_tables(parsed["table_paragraphs"],
                                    start_id=len(body_chunks) + 1)
        chunks = body_chunks + table_chunks

        old = {"chars": int(doc.get("chars") or 0),
               "paragraph_count": int(doc.get("paragraph_count") or 0),
               "chunk_count": len(doc.get("chunks") or [])}
        update_document_content(doc_id, parsed, chunks)

        LOG.info("reparse doc=%s chars %d -> %d, chunks %d -> %d",
                 doc_id, old["chars"], parsed["chars"],
                 old["chunk_count"], len(chunks))
        self._json({
            "ok": True,
            "doc": {"id": doc_id, "name": doc["name"], "title": parsed["title"],
                    "chars": parsed["chars"],
                    "paragraph_count": parsed["paragraph_count"],
                    "table_count": parsed["table_count"],
                    "chunk_count": len(chunks)},
            "before": old,
            "message": "已用当前解析器重新解析，原总结已清空",
        })

    def _summarize_stream(self, started: float):
        body = self._body()
        doc_id = body.get("doc_id") or ""
        doc = get_document(doc_id)
        if not doc:
            self._json({"error": "文档不存在"}, 404)
            return

        force = bool(body.get("force"))
        if (doc.get("summary") or "").strip() and not force:
            self._json({"summary": doc["summary"], "cached": True,
                        "tokens": 0, "mode": "cached"})
            return

        lock = _doc_lock(doc_id)
        if not lock.acquire(blocking=False):
            self._json({"error": "这份文档正在处理中，请稍候再试"}, 429)
            return

        summary = ""
        tokens = 0
        try:
            self._stream_start()
            for kind, payload in summarize_stream(doc):
                if kind == "stage":
                    self._stream_write({"type": "stage", **payload})
                elif kind == "delta":
                    self._stream_write({"type": "delta", "text": payload})
                else:
                    summary = payload.get("summary") or ""
                    tokens = int(payload.get("tokens") or 0)
                    self._stream_write({"type": "done", "tokens": tokens,
                                        "mode": payload.get("mode")})
        except Exception as e:  # noqa: BLE001
            LOG.error("summarize_stream doc=%s 失败: %s", doc_id, e)
            try:
                self._stream_write({"type": "error", "message": str(e)})
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._stream_end()
            lock.release()

        if summary:
            save_summary(doc_id, summary)

        elapsed = int((time.time() - started) * 1000)
        log_usage(doc_id, "summarize_stream", tokens, elapsed, ok=bool(summary))
        LOG.info("summarize_stream doc=%s tokens=%d ms=%d chars=%d",
                 doc_id, tokens, elapsed, len(summary))

    def _upload(self):
        body = self._body()
        name = (body.get("name") or "").strip()
        data_b64 = body.get("data") or ""

        if not name or not data_b64:
            self._json({"error": "缺少文件名或内容"}, 400)
            return

        try:
            raw = base64.b64decode(data_b64)
        except (binascii.Error, ValueError):
            self._json({"error": "文件内容不是合法 base64"}, 400)
            return

        if len(raw) > MAX_FILE_MB * 1024 * 1024:
            self._json({"error": f"文件超过 {MAX_FILE_MB} MB"}, 400)
            return

        try:
            parsed = parse(name, raw)
        except ParseError as e:
            LOG.warning("upload 解析失败 %s: %s", name, e)
            self._json({"error": str(e)}, 400)
            return

        body_chunks = chunk_paragraphs(parsed["paragraphs"])
        table_chunks = chunk_tables(parsed["table_paragraphs"],
                                    start_id=len(body_chunks) + 1)
        chunks = body_chunks + table_chunks

        doc, created = add_document(name, parsed, chunks, raw)
        LOG.info("upload %s -> doc=%s created=%s paras=%d tables=%d chunks=%d",
                 name, doc["id"], created, parsed["paragraph_count"],
                 parsed["table_count"], len(chunks))

        self._json({"doc": doc, "created": created,
                    "message": "已上传" if created else "内容相同的文档已存在，直接返回原记录"})

    def _summarize(self, started: float):
        body = self._body()
        doc_id = body.get("doc_id") or ""
        doc = get_document(doc_id)
        if not doc:
            self._json({"error": "文档不存在"}, 404)
            return

        force = bool(body.get("force"))
        if (doc.get("summary") or "").strip() and not force:
            self._json({"summary": doc["summary"], "cached": True,
                        "tokens": 0, "mode": "cached"})
            return

        lock = _doc_lock(doc_id)
        if not lock.acquire(blocking=False):
            self._json({"error": "这份文档正在处理中，请稍候再试"}, 429)
            return
        try:
            result = summarize(doc)
        except Exception as e:  # noqa: BLE001
            elapsed = int((time.time() - started) * 1000)
            log_usage(doc_id, "summarize", 0, elapsed, ok=False, detail=str(e)[:200])
            LOG.error("summarize doc=%s 失败: %s", doc_id, e)
            self._json({"error": f"总结失败：{e}"}, 500)
            return
        finally:
            lock.release()

        save_summary(doc["id"], result["summary"])
        elapsed = int((time.time() - started) * 1000)
        log_usage(doc_id, "summarize", result["tokens"], elapsed,
                  detail=f"mode={result['mode']}")
        LOG.info("summarize doc=%s tokens=%d ms=%d mode=%s",
                 doc_id, result["tokens"], elapsed, result["mode"])

        result["cached"] = False
        self._json(result)

    def _ask(self, started: float):
        body = self._body()
        doc_id = body.get("doc_id") or ""
        doc = get_document(doc_id)
        question = (body.get("question") or "").strip()
        history = body.get("history") or []

        if not doc:
            self._json({"error": "文档不存在"}, 404)
            return
        if not question:
            self._json({"error": "问题不能为空"}, 400)
            return
        if len(question) > 500:
            self._json({"error": "问题过长（上限 500 字）"}, 400)
            return
        if not isinstance(history, list):
            history = []
        history = [h for h in history if isinstance(h, dict)][-6:]

        lock = _doc_lock(doc_id)
        if not lock.acquire(blocking=False):
            self._json({"error": "这份文档正在处理中，请稍候再试"}, 429)
            return
        try:
            result = ask(doc, question, history=history)
        except Exception as e:  # noqa: BLE001
            elapsed = int((time.time() - started) * 1000)
            log_usage(doc_id, "ask", 0, elapsed, ok=False, detail=str(e)[:200])
            LOG.error("ask doc=%s 失败: %s", doc_id, e)
            self._json({"error": f"回答失败：{e}"}, 500)
            return
        finally:
            lock.release()

        elapsed = int((time.time() - started) * 1000)
        log_usage(doc_id, "ask", result["tokens"], elapsed,
                  detail=f"retrieval={result.get('retrieval')}")
        LOG.info("ask doc=%s tokens=%d ms=%d retrieval=%s q=%s",
                 doc_id, result["tokens"], elapsed,
                 result.get("retrieval"), question[:40])

        self._json(result)

    def _ask_stream(self, started: float):
        body = self._body()
        doc_id = body.get("doc_id") or ""
        doc = get_document(doc_id)
        question = (body.get("question") or "").strip()
        history = body.get("history") or []

        if not doc:
            self._json({"error": "文档不存在"}, 404)
            return
        if not question:
            self._json({"error": "问题不能为空"}, 400)
            return
        if len(question) > 500:
            self._json({"error": "问题过长（上限 500 字）"}, 400)
            return
        if not isinstance(history, list):
            history = []
        history = [h for h in history if isinstance(h, dict)][-6:]

        lock = _doc_lock(doc_id)
        if not lock.acquire(blocking=False):
            self._json({"error": "这份文档正在处理中，请稍候再试"}, 429)
            return

        tokens = 0
        answer = ""
        try:
            self._stream_start()
            for kind, payload in ask_stream(doc, question, history=history):
                if kind == "meta":
                    self._stream_write({"type": "meta", **payload})
                elif kind == "delta":
                    self._stream_write({"type": "delta", "text": payload})
                else:
                    tokens = int(payload.get("tokens") or 0)
                    answer = payload.get("answer") or ""
                    self._stream_write({"type": "done", "tokens": tokens})
        except Exception as e:  # noqa: BLE001
            LOG.error("ask_stream doc=%s 失败: %s", doc_id, e)
            try:
                self._stream_write({"type": "error", "message": str(e)})
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._stream_end()
            lock.release()

        elapsed = int((time.time() - started) * 1000)
        log_usage(doc_id, "ask_stream", tokens, elapsed, ok=bool(answer),
                  detail=f"q={question[:30]}")
        LOG.info("ask_stream doc=%s tokens=%d ms=%d chars=%d q=%s",
                 doc_id, tokens, elapsed, len(answer), question[:40])


class Server(ThreadingHTTPServer):
    """禁止端口复用：allow_reuse_address=True 时 Windows 允许多个进程
    绑同一端口，会出现「新代码起了但旧进程还在响应」的诡异情况。
    """
    allow_reuse_address = False
    daemon_threads = True


def main() -> None:
    try:
        httpd = Server((HOST, PORT), Handler)
    except OSError as e:
        LOG.error("端口 %d 已被占用（%s）。可能还有旧进程在跑，先结束它再启动。", PORT, e)
        print(f"\n[错误] 端口 {PORT} 已被占用，请先停止旧进程：\n"
              f"  netstat -ano | findstr :{PORT}\n"
              f"  taskkill /F /PID <PID>\n")
        raise SystemExit(1)

    LOG.info("文档问答智能体启动：http://%s:%d", HOST, PORT)

    # 启动时清理一次过期用量记录（默认保留 90 天）
    try:
        removed = cleanup(USAGE_RETENTION_DAYS)
        if removed:
            LOG.info("清理用量记录 %d 条（保留 %d 天）", removed, USAGE_RETENTION_DAYS)
    except Exception as e:  # noqa: BLE001
        LOG.warning("用量清理失败: %s", e)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        LOG.info("收到中断，服务停止")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
