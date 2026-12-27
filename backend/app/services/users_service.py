"""Everything touching the Users table: registration, login, lookup."""
import pymysql

ER_DUP_ENTRY = 1062  # MySQL error code for a UNIQUE constraint violation

from ..database import fetch_one, get_conn
from ..security import hash_password, verify_password


class UsernameTakenError(Exception):
    pass


def create_user(username: str, password: str, full_name: str | None) -> dict:
    pw_hash = hash_password(password)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO Users (username, password_hash, full_name)
                    VALUES (%s, %s, %s)
                    """,
                    (username, pw_hash, full_name),
                )
                cur.execute(
                    "SELECT user_id, username, full_name, cash_balance, created_at "
                    "FROM Users WHERE user_id = %s",
                    (cur.lastrowid,),
                )
                return dict(cur.fetchone())
    except pymysql.err.IntegrityError as e:
        if e.args[0] == ER_DUP_ENTRY:
            raise UsernameTakenError(f"Username '{username}' is already taken")
        raise


def authenticate_user(username: str, password: str) -> dict | None:
    row = fetch_one(
        "SELECT user_id, username, password_hash, full_name, cash_balance, created_at "
        "FROM Users WHERE username = %s",
        (username,),
    )
    if row is None:
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    row.pop("password_hash")
    return row


def get_user_by_id(user_id: int) -> dict | None:
    return fetch_one(
        "SELECT user_id, username, full_name, cash_balance, created_at "
        "FROM Users WHERE user_id = %s",
        (user_id,),
    )
