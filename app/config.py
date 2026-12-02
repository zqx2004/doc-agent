# -*- coding: utf-8 -*-
"""配置：读取 .env，零第三方依赖"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env()

API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
MODEL = os.getenv("MODEL_NAME", "deepseek-chat")

PORT = int(os.getenv("PORT", "8010"))
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "10"))
SUMMARY_MAX_CHARS = int(os.getenv("SUMMARY_MAX_CHARS", "20000"))
# 长文档分块摘要时，每批合并多少字再调一次模型
SUMMARY_BATCH_CHARS = int(os.getenv("SUMMARY_BATCH_CHARS", "8000"))
# usage_log 保留天数，启动时清理更早的记录
USAGE_RETENTION_DAYS = int(os.getenv("USAGE_RETENTION_DAYS", "90"))
TOP_K = int(os.getenv("TOP_K", "4"))
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "700"))
# 正文 + 表格的总字数不超过这个值时，整篇给模型；超过才检索
MAX_CONTEXT_CHARS = int(os.getenv("MAX_CONTEXT_CHARS", "8000"))

# 数据源：mysql 或 sqlite
DB_ENGINE = os.getenv("DB_ENGINE", "mysql").strip().lower()
DB_PATH = str(ROOT / os.getenv("DB_PATH", "data/app.db"))

MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB = os.getenv("MYSQL_DB", "doc_agent")
MYSQL_BIN = os.getenv("MYSQL_BIN", "mysql")

UPLOAD_DIR = ROOT / "uploads"
DATA_DIR = ROOT / "data"
STATIC_DIR = ROOT / "static"

# PDF 转换器（留空则自动探测 LibreOffice / DSH Kit）
PDF_CONVERTER = os.getenv("PDF_CONVERTER", "").strip()
