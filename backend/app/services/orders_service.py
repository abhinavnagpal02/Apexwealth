"""Order placement — the ONLY code path that ever writes to Holdings.

Runs as one DB transaction with explicit row locks (SELECT ... FOR UPDATE)
on the stock and the user's cash balance / existing holding, so two
concurrent orders from the same user (or against the same stock) can't
race each other into an inconsistent cash_balance or quantity.

A BUY that can't be covered, or a SELL for more shares than the user holds,
is not an application error — it's a normal outcome the schema anticipates
(Orders.status = 'REJECTED'). We still write the Orders row (so there's a
full audit trail of attempted trades) but skip the Holdings/cash mutation.
"""
from decimal import Decimal

from ..database import get_conn


class StockNotFoundError(Exception):
    pass


def place_order(user_id: int, stock_id: int, order_type: str, quantity: int) -> dict:
    """Returns {"order": {...}, "sector_id": int}. Raises StockNotFoundError
    if stock_id doesn't exist. Check order["status"] to see EXECUTED vs
    REJECTED — a REJECTED order is a successful API call, not an exception."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT stock_id, sector_id, ticker, current_price FROM Stocks WHERE stock_id = %s FOR UPDATE",
                (stock_id,),
            )
            stock = cur.fetchone()
            if stock is None:
                raise StockNotFoundError(f"No stock with stock_id={stock_id}")

            price = stock["current_price"]

            cur.execute("SELECT cash_balance FROM Users WHERE user_id = %s FOR UPDATE", (user_id,))
            user_row = cur.fetchone()

            status = "EXECUTED"
            total_cash_delta = Decimal("0")  # applied to Users.cash_balance if executed

            if order_type == "BUY":
                total_cost = price * quantity
                if user_row["cash_balance"] < total_cost:
                    status = "REJECTED"
                else:
                    total_cash_delta = -total_cost
            else:  # SELL
                cur.execute(
                    "SELECT quantity FROM Holdings WHERE user_id = %s AND stock_id = %s FOR UPDATE",
                    (user_id, stock_id),
                )
                holding = cur.fetchone()
                owned = holding["quantity"] if holding else 0
                if owned < quantity:
                    status = "REJECTED"
                else:
                    total_cash_delta = price * quantity

            cur.execute(
                """
                INSERT INTO Orders (user_id, stock_id, order_type, quantity, price_at_trade, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (user_id, stock_id, order_type, quantity, price, status),
            )
            cur.execute(
                "SELECT order_id, user_id, stock_id, order_type, quantity, price_at_trade, status, created_at "
                "FROM Orders WHERE order_id = %s",
                (cur.lastrowid,),
            )
            order = cur.fetchone()

            if status == "EXECUTED":
                cur.execute(
                    "UPDATE Users SET cash_balance = cash_balance + %s WHERE user_id = %s",
                    (total_cash_delta, user_id),
                )
                if order_type == "BUY":
                    cur.execute(
                        """
                        INSERT INTO Holdings (user_id, stock_id, quantity)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE quantity = quantity + %s
                        """,
                        (user_id, stock_id, quantity, quantity),
                    )
                else:
                    cur.execute(
                        "UPDATE Holdings SET quantity = quantity - %s WHERE user_id = %s AND stock_id = %s",
                        (quantity, user_id, stock_id),
                    )

            order["ticker"] = stock["ticker"]
            return {"order": dict(order), "sector_id": stock["sector_id"]}


def preview_order(user_id: int, stock_id: int, order_type: str, quantity: int) -> dict:
    """Read-only "what if": where would this trade leave the stock's sector
    (as a % of invested value) relative to the user's target? warning is True
    when the trade would land outside tolerance AND move further from target
    than it is now (for a first-ever investment, simply outside tolerance).
    Trades that move back toward target never warn, nor do orders that would
    be rejected anyway for insufficient cash/shares."""
    from ..database import fetch_one
    from . import market_service, portfolio_service

    stock = market_service.get_stock(stock_id)
    if stock is None:
        raise StockNotFoundError(f"No stock with stock_id={stock_id}")

    summary = portfolio_service.get_portfolio_summary(user_id)
    sector = next(s for s in summary["sectors"] if s["sector_id"] == stock["sector_id"])
    trade_value = stock["current_price"] * quantity

    if order_type == "BUY":
        feasible = summary["cash_balance"] >= trade_value
        delta = trade_value
    else:
        holding = fetch_one(
            "SELECT quantity FROM Holdings WHERE user_id = %s AND stock_id = %s", (user_id, stock_id)
        )
        feasible = (holding["quantity"] if holding else 0) >= quantity
        delta = -trade_value

    # Allocation is a share of the invested value (cash excluded), so the
    # trade changes the denominator as well as this sector's value.
    invested_after = summary["holdings_value"] + delta
    projected = (
        (sector["sector_value"] + delta) / invested_after * 100 if invested_after > 0 else Decimal("0")
    )

    target = sector["target_percent"]
    tolerance = sector["tolerance_percent"]
    warning = False
    if feasible and target is not None and invested_after > 0:
        drift_after = abs(projected - target)
        if summary["holdings_value"] > 0:
            drift_before = abs(sector["current_percent"] - target)
            warning = drift_after > tolerance and drift_after > drift_before
        else:
            # First investment: there's no "before" allocation to compare to.
            warning = drift_after > tolerance

    return {
        "warning": warning,
        "sector_name": sector["sector_name"],
        "current_percent": sector["current_percent"],
        "projected_percent": projected,
        "target_percent": target,
        "tolerance_percent": tolerance,
    }


def list_orders(user_id: int) -> list[dict]:
    from ..database import fetch_all

    return fetch_all(
        """
        SELECT o.order_id, o.user_id, o.stock_id, s.ticker, o.order_type,
               o.quantity, o.price_at_trade, o.status, o.created_at
        FROM Orders o
        JOIN Stocks s ON s.stock_id = o.stock_id
        WHERE o.user_id = %s
        ORDER BY o.created_at DESC
        """,
        (user_id,),
    )
