# -*- coding: utf-8 -*-
"""v3 数据库升级：usage_log 表 + documents.deleted_at（软删除）

幂等：重复执行只补缺的部分。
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

from app import db  # noqa: E402

MYSQL_ALTER = """
ALTER TABLE documents ADD COLUMN deleted_at DATETIME NULL;
"""

MYSQL_USAGE = """
CREATE TABLE IF NOT EXISTS usage_log (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    doc_id     VARCHAR(32),
    action     VARCHAR(24) NOT NULL,
    tokens     INT DEFAULT 0,
    elapsed_ms INT DEFAULT 0,
    ok         TINYINT DEFAULT 1,
    detail     VARCHAR(500),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    KEY idx_created (created_at),
    KEY idx_action (action)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

SQLITE_ALTER = "ALTER TABLE documents ADD COLUMN deleted_at TEXT;"

SQLITE_USAGE = """
CREATE TABLE IF NOT EXISTS usage_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id     TEXT,
    action     TEXT NOT NULL,
    tokens     INTEGER DEFAULT 0,
    elapsed_ms INTEGER DEFAULT 0,
    ok         INTEGER DEFAULT 1,
    detail     TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def main() -> None:
    print("1) 给 documents 加 deleted_at ...")
    try:
        db.execute_file(MYSQL_ALTER if db.IS_MYSQL else SQLITE_ALTER)
        print("   已添加")
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if "duplicate" in msg or "already exists" in msg:
            print("   已存在，跳过")
        else:
            print("   失败:", e)

    print("2) 建 usage_log ...")
    db.execute_file(MYSQL_USAGE if db.IS_MYSQL else SQLITE_USAGE)

    print("3) 校验 ...")
    cols = db.query("SELECT COUNT(*) AS n FROM documents")
    print(f"   documents {cols[0]['n']} 行")
    usage = db.query("SELECT COUNT(*) AS n FROM usage_log")
    print(f"   usage_log {usage[0]['n']} 行")
    print(f"\n完成。引擎：{db.ping()}")


if __name__ == "__main__":
    main()
