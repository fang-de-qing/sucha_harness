"""MySQL 客户端：连接、查询、事务。任务单任务二的数据服务底座。

规矩（承 my-harness store/mysql/client.py）：
1. 驱动延迟导入——没装 pymysql 时 is_configured() 仍为 True 但连接时报错，
   上层捕获后降级，服务不崩。
2. 连接不缓存全局单例，短连接够用；事务用 with mysql_conn() 显式圈定。
3. DSN 只从 settings.mysql.dsn（.env）读，密码不落在代码/日志/提交材料里。
"""

from __future__ import annotations

import contextlib
import urllib.parse as _up

from app.config.settings import settings


class MysqlUnavailable(RuntimeError):
    """MySQL 未配置或连不上——上层据此走降级路径。"""


# database 参数的哨兵：默认值表示"连演示库"，显式传 None 表示"不选库"（建库阶段用）
DEFAULT_DB = object()


def _conn_kwargs(database=DEFAULT_DB) -> dict:
    dsn = settings.mysql.dsn
    if not dsn:
        raise MysqlUnavailable("MYSQL__DSN 未配置")
    p = _up.urlparse(dsn)
    db = settings.mysql.demo_db if database is DEFAULT_DB else database
    return {
        "host": p.hostname or "127.0.0.1",
        "port": p.port or 3306,
        "user": _up.unquote(p.username or ""),
        "password": _up.unquote(p.password or ""),
        "charset": "utf8mb4",
        "autocommit": False,
        "init_command": "SET time_zone = '+08:00'",
        "database": db,
    }


def connect(database=DEFAULT_DB):
    """新建短连接。database=DEFAULT_DB 连演示库；显式 None 连实例默认库（建库用）。"""
    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover
        raise MysqlUnavailable("pymysql 未安装") from exc
    try:
        return pymysql.connect(**_conn_kwargs(database))
    except Exception as exc:
        raise MysqlUnavailable(f"{type(exc).__name__}: {exc}") from exc


@contextlib.contextmanager
def mysql_conn(database=DEFAULT_DB):
    """事务上下文：正常退出提交，异常回滚并关闭。"""
    conn = connect(database)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query(sql: str, params: tuple | dict = (), *, database=DEFAULT_DB) -> list[dict]:
    """SELECT → list[dict]。"""
    with mysql_conn(database) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(cols, row)) for row in cur.fetchall()]


def execute(sql: str, params: tuple | dict = (), *, database=DEFAULT_DB) -> int:
    """单条写语句，独立事务，返回受影响行数。"""
    with mysql_conn(database) as conn:
        with conn.cursor() as cur:
            return cur.execute(sql, params)
