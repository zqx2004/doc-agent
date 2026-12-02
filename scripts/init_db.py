# -*- coding: utf-8 -*-
"""初始化数据库：建库、建表（MySQL / SQLite 都支持）

用法：
    python scripts/init_db.py          # 建表（已有表会保留数据）
    python scripts/init_db.py --drop   # 先删表再建（清空数据）
"""
from __future__ import annotations

import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db                      # noqa: E402
from app.config import DB_PATH, MYSQL_DB  # noqa: E402

CREATE_DB_MYSQL = (
    f"CREATE DATABASE IF NOT EXISTS `{MYSQL_DB}` "
    "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")

MYSQL_TABLES = """
CREATE TABLE IF NOT EXISTS documents (
    id              VARCHAR(32) PRIMARY KEY,
    name            VARCHAR(255) NOT NULL,
    title           VARCHAR(255),
    chars           INT DEFAULT 0,
    paragraph_count INT DEFAULT 0,
    table_count     INT DEFAULT 0,
    chunk_count     INT DEFAULT 0,
    summary         MEDIUMTEXT,
    paragraphs      MEDIUMTEXT,
    created_at      DATETIME,
    KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS doc_chunks (
    id       INT AUTO_INCREMENT PRIMARY KEY,
    doc_id   VARCHAR(32) NOT NULL,
    chunk_id INT NOT NULL,
    text     MEDIUMTEXT,
    chars    INT DEFAULT 0,
    is_table TINYINT DEFAULT 0,
    KEY idx_doc (doc_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

SQLITE_TABLES = """
CREATE TABLE IF NOT EXISTS documents (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    title           TEXT,
    chars           INTEGER DEFAULT 0,
    paragraph_count INTEGER DEFAULT 0,
    table_count     INTEGER DEFAULT 0,
    chunk_count     INTEGER DEFAULT 0,
    summary         TEXT,
    paragraphs      TEXT,
    created_at      TEXT
);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id   TEXT NOT NULL,
    chunk_id INTEGER NOT NULL,
    text     TEXT,
    chars    INTEGER DEFAULT 0,
    is_table INTEGER DEFAULT 0
);
"""

DROP_MYSQL = "DROP TABLE IF EXISTS doc_chunks; DROP TABLE IF EXISTS documents;"
DROP_SQLITE = "DROP TABLE IF EXISTS doc_chunks; DROP TABLE IF EXISTS documents;"


def main() -> None:
    drop = "--drop" in sys.argv

    if db.IS_MYSQL:
        print("1) 建库 ...")
        db.execute_file(CREATE_DB_MYSQL, with_db=False)
        if drop:
            print("2) 删旧表 ...")
            db.execute_file(DROP_MYSQL)
        print("3) 建表 ...")
        db.execute_file(MYSQL_TABLES)
    else:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        if drop:
            print("2) 删旧表 ...")
            db.execute_file(DROP_SQLITE)
        print("3) 建表 ...")
        db.execute_file(SQLITE_TABLES)

    print("4) 校验 ...")
    for t in ("documents", "doc_chunks"):
        n = db.query(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
        print(f"   {t:12s} {n}")

    print(f"\n完成。引擎：{db.ping()}")


if __name__ == "__main__":
    main()
