"""Rebalancing-alert engine. This is the "rebalancing-alert" half of
ApexWealth: whenever a trade executes, a price moves (market simulator or
admin), or a target is edited, we recompute the affected user(s)' sector
allocation and log an Alert_Log snapshot if it has drifted outside their
stated tolerance.

One alert per breach: Target_Allocations.alert_open records that the
current breach has already been alerted, so a sector that stays out of
tolerance doesn't log again on every check. The flag clears (re-arming the
alert) when the sector comes back within tolerance or the user edits that
target. Alert_Log.seen_at tracks which alerts the user has dismissed in the
frontend's pop-up.
"""
from ..database import fetch_all, get_conn
from . import portfolio_service


def check_rebalance_for_user(user_id: int) -> list[dict]:
    """Evaluate every sector this user has a target on, logging an alert for
    each new breach and re-arming targets that are back within tolerance.
    Returns the alerts logged by this call."""
    summary = portfolio_service.get_portfolio_summary(user_id)
    by_sector = {s["sector_id"]: s for s in summary["sectors"]}
    targets = fetch_all(
        "SELECT target_id, sector_id, alert_open FROM Target_Allocations WHERE user_id = %s",
        (user_id,),
    )

    fired = []
    for t in targets:
        sector = by_sector[t["sector_id"]]
        if sector["out_of_tolerance"]:
            if not t["alert_open"]:
                alert = _open_alert(user_id, t["target_id"], sector)
                if alert:
                    fired.append(alert)
        elif t["alert_open"]:
            _execute("UPDATE Target_Allocations SET alert_open = FALSE WHERE target_id = %s", (t["target_id"],))
    return fired


def recheck_all_targets() -> list[dict]:
    """Re-evaluate every user who has targets. Used after a price move, which
    shifts every sector's share of each holder's invested value."""
    fired = []
    for row in fetch_all("SELECT DISTINCT user_id FROM Target_Allocations"):
        fired.extend(check_rebalance_for_user(row["user_id"]))
    return fired


def _open_alert(user_id: int, target_id: int, sector: dict) -> dict | None:
    """Mark the target's breach as alerted and log the snapshot, atomically.
    The conditional UPDATE means that if two checks race (e.g. a trade and a
    simulator tick), only the one that flips alert_open logs the alert."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE Target_Allocations SET alert_open = TRUE WHERE target_id = %s AND alert_open = FALSE",
                (target_id,),
            )
            if cur.rowcount == 0:
                return None
            cur.execute(
                """
                INSERT INTO Alert_Log (user_id, sector_id, target_percent, current_percent, drift_percent)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (user_id, sector["sector_id"], sector["target_percent"],
                 sector["current_percent"], sector["drift_percent"]),
            )
            cur.execute(
                "SELECT alert_id, user_id, sector_id, target_percent, current_percent, drift_percent, triggered_at "
                "FROM Alert_Log WHERE alert_id = %s",
                (cur.lastrowid,),
            )
            return dict(cur.fetchone())


def _execute(sql: str, params: tuple) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def list_alerts(user_id: int, unseen_only: bool = False) -> list[dict]:
    return fetch_all(
        f"""
        SELECT al.alert_id, al.sector_id, sec.sector_name, al.target_percent,
               al.current_percent, al.drift_percent, al.triggered_at, al.seen_at
        FROM Alert_Log al
        JOIN Sectors sec ON sec.sector_id = al.sector_id
        WHERE al.user_id = %s {"AND al.seen_at IS NULL" if unseen_only else ""}
        ORDER BY al.triggered_at DESC, al.alert_id DESC
        """,
        (user_id,),
    )


def mark_seen(user_id: int, alert_ids: list[int]) -> int:
    """Dismiss the given alerts (only the caller's own). Returns rows updated."""
    if not alert_ids:
        return 0
    placeholders = ", ".join(["%s"] * len(alert_ids))
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE Alert_Log SET seen_at = CURRENT_TIMESTAMP "
                f"WHERE user_id = %s AND seen_at IS NULL AND alert_id IN ({placeholders})",
                (user_id, *alert_ids),
            )
            return cur.rowcount
