"""
Create the ApexWealth database and load the demo data from
database/apexwealth_schema.sql, using the MySQL login in backend/.env.

The launcher runs this (with the backend's venv Python) when the backend
reports that the database doesn't exist yet. You can also run it by hand:

    Windows:      backend\\venv\\Scripts\\python launcher\\setup_database.py
    macOS/Linux:  backend/venv/bin/python launcher/setup_database.py

Careful: the schema script drops and recreates every ApexWealth table, so
running it on an existing database wipes its users, orders and alerts.
"""
import re
import sys
from pathlib import Path

import pymysql
from dotenv import dotenv_values
from pymysql.constants import CLIENT

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / "backend" / ".env"
SCHEMA = ROOT / "database" / "apexwealth_schema.sql"


def main() -> int:
    cfg = dotenv_values(ENV_FILE)
    db = cfg.get("MYSQL_DATABASE") or "apexwealth"
    if not re.fullmatch(r"[A-Za-z0-9_]+", db):
        print(f"MYSQL_DATABASE={db!r} isn't a plain database name - fix it in backend/.env")
        return 1

    sql = SCHEMA.read_text(encoding="utf-8")
    # The schema file hard-codes `apexwealth`; follow MYSQL_DATABASE if it says otherwise.
    sql = re.sub(r"(?im)^(\s*CREATE\s+DATABASE\s+IF\s+NOT\s+EXISTS\s+)`?apexwealth`?", rf"\g<1>`{db}`", sql)
    sql = re.sub(r"(?im)^(\s*USE\s+)`?apexwealth`?", rf"\g<1>`{db}`", sql)

    host = cfg.get("MYSQL_HOST") or "localhost"
    port = int(cfg.get("MYSQL_PORT") or 3306)
    print(f"Connecting to MySQL at {host}:{port} as {cfg.get('MYSQL_USER') or 'root'}...")
    conn = pymysql.connect(
        host=host,
        port=port,
        user=cfg.get("MYSQL_USER") or "root",
        password=cfg.get("MYSQL_PASSWORD") or "",
        client_flag=CLIENT.MULTI_STATEMENTS,
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            while cur.nextset():
                pass
            cur.execute(f"SELECT COUNT(*) FROM `{db}`.Stocks")
            stocks = cur.fetchone()[0]
    finally:
        conn.close()
    print(f"Database '{db}' is ready ({stocks} demo stocks loaded).")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except pymysql.MySQLError as e:
        print(f"MySQL error: {e}")
        sys.exit(1)
