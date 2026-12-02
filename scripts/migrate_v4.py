# -*- coding: utf-8 -*-
"""v4 升级：documents.summary_stale（正文更新后旧总结标记为过期）

幂等：重复执行只补缺的部分。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db  # noqa: E402

MYSQL = "ALTER TABLE documents ADD COLUMN summary_stale TINYINT DEFAULT 0;"
SQLITE = "ALTER TABLE documents ADD COLUMN summary_stale INTEGER DEFAULT 0;"


def main() -> None:
    print("1) 给 documents 加 summary_stale ...")
    try:
        db.execute_file(MYSQL if db.IS_MYSQL else SQLITE)
        print("   已添加")
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if "duplicate" in msg or "already exists" in msg:
            print("   已存在，跳过")
        else:
            print("   失败:", e)

    rows = db.query("SELECT COUNT(*) AS n FROM documents")
    print(f"2) documents {rows[0]['n']} 行")
    print(f"\n完成。引擎：{db.ping()}")


if __name__ == "__main__":
    main()
