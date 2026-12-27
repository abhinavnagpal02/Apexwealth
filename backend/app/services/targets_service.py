"""Target_Allocations CRUD. UNIQUE(user_id, sector_id) means "set a target"
and "update a target" are the same INSERT ... ON DUPLICATE KEY UPDATE statement."""
from decimal import Decimal

from ..database import fetch_all, get_conn


class TargetTotalExceededError(Exception):
    pass


def upsert_target(user_id: int, sector_id: int, target_percent: Decimal, tolerance_percent: Decimal) -> dict:
    """Raises TargetTotalExceededError if the user's targets across all
    sectors would sum to more than 100% of the invested value. (Less than
    100% is allowed while targets are still being set up.)"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Lock the user row so two concurrent saves can't both pass the check.
            cur.execute("SELECT user_id FROM Users WHERE user_id = %s FOR UPDATE", (user_id,))
            cur.execute(
                "SELECT COALESCE(SUM(target_percent), 0) AS other_total "
                "FROM Target_Allocations WHERE user_id = %s AND sector_id <> %s",
                (user_id, sector_id),
            )
            other_total = cur.fetchone()["other_total"]
            if other_total + target_percent > 100:
                raise TargetTotalExceededError(
                    f"Targets across all sectors can't exceed 100%. Your other sectors already "
                    f"use {other_total}%, so this sector can be at most {100 - other_total}%."
                )

            cur.execute(
                """
                INSERT INTO Target_Allocations (user_id, sector_id, target_percent, tolerance_percent)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE target_percent = %s,
                                        tolerance_percent = %s,
                                        alert_open = FALSE  -- edited target: re-arm its alert
                """,
                (user_id, sector_id, target_percent, tolerance_percent, target_percent, tolerance_percent),
            )
            cur.execute(
                "SELECT target_id, user_id, sector_id, target_percent, tolerance_percent, last_rebalanced_at "
                "FROM Target_Allocations WHERE user_id = %s AND sector_id = %s",
                (user_id, sector_id),
            )
            return dict(cur.fetchone())


def list_targets(user_id: int) -> list[dict]:
    return fetch_all(
        """
        SELECT ta.target_id, ta.user_id, ta.sector_id, sec.sector_name,
               ta.target_percent, ta.tolerance_percent, ta.last_rebalanced_at
        FROM Target_Allocations ta
        JOIN Sectors sec ON sec.sector_id = ta.sector_id
        WHERE ta.user_id = %s
        ORDER BY sec.sector_name
        """,
        (user_id,),
    )


def delete_target(user_id: int, target_id: int) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM Target_Allocations WHERE target_id = %s AND user_id = %s",
                (target_id, user_id),
            )
            return cur.rowcount > 0
