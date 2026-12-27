"""
Keeps the database in step with database/apexwealth_schema.sql: whenever the
file's contents change, the whole script is re-run against MySQL, so edits to
tables or seed data show up in the app without running anything by hand.

The script drops and recreates every table, so each reload wipes users,
orders, targets and alerts. Turn it off with SCHEMA_AUTO_RELOAD=false.

The hash of the last applied file is kept in backend/.schema_applied, so an
edit made while the backend was stopped is applied on the next start. With no
marker yet (first run), the database is assumed to match the current file.

/health reports `schema_version` (and `schema_error` if the last reload
failed); the frontend polls it and logs everyone out after a reload.
"""
import asyncio
import hashlib
import logging
import re
from pathlib import Path

import pymysql
from pymysql.constants import CLIENT

from . import config, db_rules

log = logging.getLogger("uvicorn.error")

MARKER = Path(__file__).resolve().parent.parent / ".schema_applied"
POLL_SECONDS = 2

version: str | None = None  # hash of the schema the database was last built from
error: str | None = None    # why the last reload failed, if it did


def _file_hash() -> str | None:
    try:
        data = Path(config.SCHEMA_FILE).read_bytes()
    except OSError:
        return None
    if not data.strip():
        return None  # editors can briefly leave the file empty while saving
    return hashlib.sha256(data).hexdigest()[:16]


def _apply_schema() -> None:
    sql = Path(config.SCHEMA_FILE).read_text(encoding="utf-8")
    db = config.MYSQL_DATABASE
    if not re.fullmatch(r"[A-Za-z0-9_]+", db):
        raise RuntimeError(f"MYSQL_DATABASE={db!r} isn't a plain database name")
    # The schema file hard-codes `apexwealth`; follow MYSQL_DATABASE if it says otherwise.
    sql = re.sub(r"(?im)^(\s*CREATE\s+DATABASE\s+IF\s+NOT\s+EXISTS\s+)`?apexwealth`?", rf"\g<1>`{db}`", sql)
    sql = re.sub(r"(?im)^(\s*USE\s+)`?apexwealth`?", rf"\g<1>`{db}`", sql)

    conn = pymysql.connect(
        host=config.MYSQL_HOST,
        port=config.MYSQL_PORT,
        user=config.MYSQL_USER,
        password=config.MYSQL_PASSWORD,
        client_flag=CLIENT.MULTI_STATEMENTS,
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            while cur.nextset():
                pass
    finally:
        conn.close()


def _sync() -> None:
    """Apply the schema file if it changed since it was last applied."""
    global version, error
    current = _file_hash()
    if current is None or current == version:
        return
    log.info("Schema file changed - reloading the database from %s", config.SCHEMA_FILE)
    try:
        _apply_schema()
        error = None
        log.info("Database reloaded from the schema file")
    except Exception as e:
        # Remember this version anyway, so a broken file isn't retried every
        # poll; fixing and saving it again triggers the next attempt.
        error = str(e)
        log.error("Reloading the schema failed: %s", e)
    db_rules.reset()
    version = current
    MARKER.write_text(current, encoding="utf-8")


def init() -> None:
    """Called at startup: catch up on edits made while the backend was down."""
    global version
    if MARKER.exists():
        version = MARKER.read_text(encoding="utf-8").strip() or None
        _sync()
    else:
        version = _file_hash()
        if version:
            MARKER.write_text(version, encoding="utf-8")


async def watch_forever() -> None:
    """Background loop started from app startup; cancelled on shutdown."""
    log.info("Watching %s for changes", config.SCHEMA_FILE)
    while True:
        await asyncio.sleep(POLL_SECONDS)
        before = _file_hash()
        if before is None or before == version:
            continue
        await asyncio.sleep(1)  # let the editor finish writing the file
        if _file_hash() == before:
            await asyncio.to_thread(_sync)
