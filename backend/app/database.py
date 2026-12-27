"""
Thin MySQL access layer built directly on PyMySQL — deliberately no
ORM. Every query the services run is plain, visible SQL (see app/services/*),
which is the point for a DBMS-focused project: the database logic is not
hidden behind an abstraction layer.

Usage:
    from app.database import get_conn

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            ...
    # commits automatically on clean exit, rolls back on exception
"""
import queue
from contextlib import contextmanager

import pymysql
import pymysql.cursors

from . import config

_pool: queue.LifoQueue | None = None
_maxconn = 10


def _connect() -> pymysql.connections.Connection:
    return pymysql.connect(
        host=config.MYSQL_HOST,
        port=config.MYSQL_PORT,
        database=config.MYSQL_DATABASE,
        user=config.MYSQL_USER,
        password=config.MYSQL_PASSWORD,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


def init_pool(minconn: int = 1, maxconn: int = 10) -> None:
    """PyMySQL has no built-in pool, so keep a small queue of idle connections."""
    global _pool, _maxconn
    if _pool is not None:
        return
    _maxconn = maxconn
    _pool = queue.LifoQueue(maxsize=maxconn)
    for _ in range(minconn):
        _pool.put(_connect())


def close_pool() -> None:
    global _pool
    if _pool is not None:
        while not _pool.empty():
            _pool.get_nowait().close()
        _pool = None


@contextmanager
def get_conn():
    """Borrow a connection from the pool. Commits on success, rolls back and
    re-raises on any exception, always returns the connection to the pool."""
    if _pool is None:
        init_pool()
    pool = _pool  # keep our own reference: close_pool() may reset _pool meanwhile
    try:
        conn = pool.get_nowait()
        conn.ping(reconnect=True)  # idle connections may have been dropped by the server
    except queue.Empty:
        conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        if pool is not _pool:
            conn.close()  # the pool was closed (shutdown) while this connection was in use
        else:
            try:
                pool.put_nowait(conn)
            except queue.Full:
                conn.close()


def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]


def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None


def execute(sql: str, params: tuple = ()) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
