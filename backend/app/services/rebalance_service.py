"""Execute rebalancing: place the suggested trades (see
portfolio_service.get_rebalance_suggestions) as real orders, to move each
user's sectors back toward their targets. Used by the "Execute suggested
trades" button and the admin "rebalance all" demo helper; every trade goes through the normal order path and shows up
in the user's order history."""
from decimal import Decimal

from ..database import execute, fetch_all
from . import alerts_service, orders_service, portfolio_service


def rebalance_user(user_id: int) -> list[dict]:
    """Place this user's rebalancing orders (sells first, so they fund the
    buys). Returns the orders placed."""
    suggestions = portfolio_service.get_rebalance_suggestions(user_id, min_trade_percent=Decimal("0"))
    placed = []
    for t in suggestions["trades"]:
        result = orders_service.place_order(user_id, t["stock_id"], t["order_type"], t["quantity"])
        placed.append({**result["order"], "ticker": t["ticker"]})
    # Record when this user's targets were last rebalanced (only if a trade
    # actually went through).
    if any(o["status"] == "EXECUTED" for o in placed):
        execute(
            "UPDATE Target_Allocations SET last_rebalanced_at = CURRENT_TIMESTAMP WHERE user_id = %s",
            (user_id,),
        )
    # Sectors are back within tolerance -> this also re-arms their alerts.
    alerts_service.check_rebalance_for_user(user_id)
    return placed


def rebalance_all() -> list[dict]:
    """Rebalance every user who has targets. Returns one summary per user."""
    out = []
    for u in fetch_all(
        "SELECT DISTINCT u.user_id, u.username FROM Users u "
        "JOIN Target_Allocations t ON t.user_id = u.user_id ORDER BY u.user_id"
    ):
        orders = rebalance_user(u["user_id"])
        summary = portfolio_service.get_portfolio_summary(u["user_id"])
        out.append(
            {
                "username": u["username"],
                "orders": orders,
                "sectors": [
                    {
                        "sector_name": s["sector_name"],
                        "current_percent": s["current_percent"],
                        "target_percent": s["target_percent"],
                        "in_range": not s["out_of_tolerance"],
                    }
                    for s in summary["sectors"]
                    if s["target_percent"] is not None
                ],
            }
        )
    return out
