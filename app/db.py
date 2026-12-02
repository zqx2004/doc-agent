# -*- coding: utf-8 -*-
"""统一数据访问层（SQLite / MySQL 双引擎）

MySQL 优先用 PyMySQL 长连接（每线程一条，复用连接、断线重连）；
没装 PyMySQL 时自动降级为调用 mysql.exe 子进程，保证换台机器也能跑。

对外：query / execute / execute_file / ping
SQL 里统一用 ? 占位符。
"""
import datetime
import decimal
import sqlite3
import subprocess
import threading

from app.config import (DB_ENGINE, DB_PATH, MYSQL_BIN, MYSQL_DB, MYSQL_HOST,
                        MYSQL_PASSWORD, MYSQL_PORT, MYSQL_USER)

IS_MYSQL = DB_ENGINE == "mysql"

try:
    import pymysql
    from pymysql.cursors import DictCursor
    HAS_PYMYSQL = True
except ImportError:                      # 没装驱动时退回命令行客户端
    pymysql = None
    DictCursor = None
    HAS_PYMYSQL = False

_local = threading.local()


# ---------------- PyMySQL 长连接 ----------------
def _connect():
    return pymysql.connect(
        host=MYSQL_HOST,
        port=MYSQL_PORT,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=5,
        read_timeout=60,
        write_timeout=60,
    )


def _pymysql_conn():
    """每个线程持有一条连接；断开或失效时重建"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _connect()
        _local.conn = conn
        return conn

    try:
        conn.ping(reconnect=True)        # 短连接超时后自动重连
    except Exception:                     # noqa: BLE001
        try:
            conn.close()
        except Exception:                 # noqa: BLE001
            pass
        conn = _connect()
        _local.conn = conn
    return conn


def _normalize(row: dict) -> dict:
    """把 datetime / Decimal / bytes 转成能 JSON 序列化的类型"""
    out = {}
    for key, value in row.items():
        if isinstance(value, datetime.datetime):
            out[key] = value.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(value, datetime.date):
            out[key] = value.strftime("%Y-%m-%d")
        elif isinstance(value, decimal.Decimal):
            out[key] = float(value)
        elif isinstance(value, bytes):
            out[key] = value.decode("utf-8", "ignore")
        else:
            out[key] = value
    return out


# ---------------- 降级：mysql.exe 子进程 ----------------
_ESCAPES = {"n": "\n", "t": "\t", "0": "\x00", "\\": "\\", "r": "\r"}


def _unescape(text: str) -> str:
    if "\\" not in text:
        return text
    out, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    text = text.replace("\\", "\\\\").replace("'", "\\'")
    text = text.replace("\n", "\\n").replace("\r", "\\r").replace("\x00", "")
    return f"'{text}'"


def _bind(sql: str, params: tuple) -> str:
    parts = sql.split("?")
    if len(parts) - 1 != len(params):
        raise ValueError(f"占位符({len(parts) - 1})与参数({len(params)})数量不一致")
    out = parts[0]
    for value, tail in zip(params, parts[1:]):
        out += _literal(value) + tail
    return out


def _mysql_args(with_db: bool = True) -> list:
    args = [
        MYSQL_BIN,
        f"--host={MYSQL_HOST}",
        f"--port={MYSQL_PORT}",
        f"--user={MYSQL_USER}",
        f"--password={MYSQL_PASSWORD}",
        "--batch",
        "--default-character-set=utf8mb4",
        "--connect-timeout=5",
    ]
    if with_db:
        args.append(MYSQL_DB)
    return args


def _cli_run(sql: str, with_db: bool = True, timeout: int = 20) -> str:
    """调用 mysql.exe 执行 SQL。

    这里用二进制模式读输出，不用 text=True：Python 的 universal newlines
    会把字段里的裸 '\\r' 也转成 '\\n'，导致一行的内容被拆成多行、
    TSV 字段错位（表现就是 KeyError: 'chars'）。
    """
    proc = subprocess.run(
        _mysql_args(with_db), input=sql.encode("utf-8"),
        capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(_clean_error(proc.stderr.decode("utf-8", "replace")))
    return proc.stdout.decode("utf-8", "replace")


def _clean_error(stderr: str) -> str:
    for line in (stderr or "").splitlines():
        if "ERROR" in line:
            return line.strip()
    return (stderr or "mysql 执行失败").strip()[:300]


def _parse_tsv(output: str) -> list:
    # 二进制读取保留了 CRLF，行尾的 \r 要去掉；字段内部的 \r 在行中间，不受影响
    lines = [line.rstrip("\r") for line in output.rstrip("\n").split("\n")]
    if not lines or lines == [""]:
        return []
    header = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        if line == "":
            continue
        values = line.split("\t")
        rows.append({h: (None if v == "NULL" else _unescape(v))
                     for h, v in zip(header, values)})
    return rows


# ---------------- 对外接口 ----------------
def _sql_for_pymysql(sql: str) -> str:
    """项目统一用 ? 占位符；pymysql 只认 %s，这里做一次转换。

    只替换占位符——本项目的 SQL 里没有字符串字面量包含 '?' 的情况。
    """
    return sql.replace("?", "%s")


def query(sql: str, params: tuple = ()) -> list:
    if not IS_MYSQL:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql, params)]

    if HAS_PYMYSQL:
        with _pymysql_conn().cursor() as cur:
            cur.execute(_sql_for_pymysql(sql), params)
            return [_normalize(dict(r)) for r in cur.fetchall()]

    return _parse_tsv(_cli_run(_bind(sql, params)))


def execute(sql: str, params: tuple = ()) -> None:
    if not IS_MYSQL:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(sql, params)
        return

    if HAS_PYMYSQL:
        with _pymysql_conn().cursor() as cur:
            cur.execute(_sql_for_pymysql(sql), params)
        return

    _cli_run(_bind(sql, params))


def execute_file(sql: str, with_db: bool = True) -> None:
    """执行多语句脚本（建库/建表用）"""
    if not IS_MYSQL:
        with sqlite3.connect(DB_PATH) as conn:
            conn.executescript(sql)
        return

    if HAS_PYMYSQL:
        statements = [s.strip() for s in sql.split(";") if s.strip()]
        with _pymysql_conn().cursor() as cur:
            for stmt in statements:
                try:
                    cur.execute(stmt)
                except Exception as e:   # noqa: BLE001
                    msg = str(e)
                    # 幂等脚本：列已存在 / 表已存在的报错跳过
                    if "Duplicate column" in msg or "already exists" in msg:
                        continue
                    raise
        return

    _cli_run(sql, with_db=with_db)


def ping() -> dict:
    if not IS_MYSQL:
        with sqlite3.connect(DB_PATH) as conn:
            return {"engine": "sqlite",
                    "version": conn.execute("SELECT sqlite_version()").fetchone()[0]}

    if HAS_PYMYSQL:
        rows = query("SELECT VERSION() AS version")
        return {"engine": "mysql", "driver": "pymysql",
                "version": rows[0]["version"] if rows else "?"}

    rows = _parse_tsv(_cli_run("SELECT VERSION() AS version;"))
    return {"engine": "mysql", "driver": "mysql.exe",
            "version": rows[0]["version"] if rows else "?"}
