"""Sectors & Stocks: read-only for investors, price updates for admin only."""
from decimal import Decimal

from ..database import fetch_all, fetch_one, get_conn


def list_sectors() -> list[dict]:
    return fetch_all("SELECT sector_id, sector_name FROM Sectors ORDER BY sector_name")


def list_stocks() -> list[dict]:
    return fetch_all(
        """
        SELECT s.stock_id, s.ticker, s.company_name, s.sector_id,
               sec.sector_name, s.current_price
        FROM Stocks s
        JOIN Sectors sec ON sec.sector_id = s.sector_id
        ORDER BY sec.sector_name, s.ticker
        """
    )


def get_stock(stock_id: int) -> dict | None:
    return fetch_one(
        """
        SELECT s.stock_id, s.ticker, s.company_name, s.sector_id,
               sec.sector_name, s.current_price
        FROM Stocks s
        JOIN Sectors sec ON sec.sector_id = s.sector_id
        WHERE s.stock_id = %s
        """,
        (stock_id,),
    )


def update_stock_price(stock_id: int, new_price: Decimal) -> dict | None:
    """Admin price change for one stock: simulate market movement.
    Returns the updated row, or None if stock_id doesn't exist."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE Stocks SET current_price = %s WHERE stock_id = %s",
                (new_price, stock_id),
            )
            # MySQL has no RETURNING; re-read the row (rowcount is 0 when the
            # price is unchanged, so it can't be used to detect a missing stock).
            cur.execute(
                "SELECT stock_id, ticker, company_name, sector_id, current_price FROM Stocks WHERE stock_id = %s",
                (stock_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            cur.execute(
                "INSERT INTO Price_History (stock_id, price) VALUES (%s, %s)", (stock_id, new_price)
            )
            return dict(row)


def list_stocks_live(points: int = 40) -> list[dict]:
    """Every stock with its last `points` recorded prices (oldest first), for
    the live Market tab. ROW_NUMBER() picks the latest N rows per stock in
    one query rather than one query per stock."""
    stocks = list_stocks()
    history = fetch_all(
        """
        SELECT stock_id, price, recorded_at
        FROM (
            SELECT stock_id, price, recorded_at,
                   ROW_NUMBER() OVER (PARTITION BY stock_id
                                      ORDER BY recorded_at DESC, history_id DESC) AS rn
            FROM Price_History
        ) ranked
        WHERE rn <= %s
        ORDER BY stock_id, recorded_at, rn DESC
        """,
        (points,),
    )
    by_stock: dict[int, list[dict]] = {}
    for h in history:
        by_stock.setdefault(h["stock_id"], []).append(h)

    out = []
    for s in stocks:
        pts = by_stock.get(s["stock_id"]) or [{"price": s["current_price"], "recorded_at": None}]
        price = s["current_price"]
        prev = pts[-2]["price"] if len(pts) > 1 else price
        first = pts[0]["price"]
        out.append(
            {
                **s,
                "previous_price": prev,
                "change": price - prev,
                "change_percent": (price - prev) / prev * 100 if prev else Decimal("0"),
                "window_change_percent": (price - first) / first * 100 if first else Decimal("0"),
                "window_start": pts[0]["recorded_at"],
                "updated_at": pts[-1]["recorded_at"],
                "history": [p["price"] for p in pts],
            }
        )
    return out


def shock_sector(sector_name: str, percent: Decimal) -> list[dict] | None:
    """Move every stock in one sector by `percent` (e.g. 60 = +60%) in one
    transaction, recording each new price in Price_History. Used to stage a
    sudden market move for demos. Returns the updated stocks, or None if the
    sector doesn't exist."""
    factor = 1 + percent / 100
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT sector_id FROM Sectors WHERE sector_name = %s", (sector_name,))
            sector = cur.fetchone()
            if sector is None:
                return None
            cur.execute(
                "SELECT stock_id, current_price FROM Stocks WHERE sector_id = %s FOR UPDATE",
                (sector["sector_id"],),
            )
            for s in cur.fetchall():
                new_price = max((s["current_price"] * factor).quantize(Decimal("0.01")), Decimal("1.00"))
                cur.execute("UPDATE Stocks SET current_price = %s WHERE stock_id = %s", (new_price, s["stock_id"]))
                cur.execute("INSERT INTO Price_History (stock_id, price) VALUES (%s, %s)", (s["stock_id"], new_price))
            sector_id = sector["sector_id"]
    return [s for s in list_stocks() if s["sector_id"] == sector_id]
