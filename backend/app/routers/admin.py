"""Admin surface. Deliberately small: admin can only simulate the market
(set one stock's price, or move a whole sector) and run the "rebalance all"
demo helper, which places orders through the normal order path. There is
no admin user table — access is gated by a shared secret (X-Admin-Key
header), not a Users row."""
from fastapi import APIRouter, Depends, HTTPException, status

from .. import db_rules, schemas
from ..deps import require_admin
from ..services import alerts_service, market_service, rebalance_service

router = APIRouter(prefix="/admin", tags=["admin"])


@router.put("/stocks/{stock_id}/price", response_model=schemas.StockOut)
def update_price(stock_id: int, body: schemas.PriceUpdate, _: None = Depends(require_admin)):
    db_rules.check("Stocks", {"current_price": body.current_price})
    updated = market_service.update_stock_price(stock_id, body.current_price)
    if updated is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No stock with stock_id={stock_id}")

    # Price moved -> this sector's value changed, which shifts every sector's
    # share of each holder's invested value. Re-check all targets.
    alerts_service.recheck_all_targets()

    return market_service.get_stock(stock_id)


@router.post("/market-shock", response_model=schemas.MarketShockOut)
def market_shock(body: schemas.MarketShockIn, _: None = Depends(require_admin)):
    """Demo helper: move a whole sector at once (default Energy +60%), then
    re-check every user's targets so the resulting breaches alert right away."""
    stocks = market_service.shock_sector(body.sector_name, body.percent)
    if stocks is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No sector named '{body.sector_name}'")
    fired = alerts_service.recheck_all_targets()
    return {"sector_name": body.sector_name, "percent": body.percent, "stocks": stocks, "alerts_logged": len(fired)}


@router.post("/rebalance-all", response_model=list[schemas.UserRebalanceOut])
def rebalance_all(_: None = Depends(require_admin)):
    """Demo helper: for every user with targets, place the suggested trades
    as real orders so their portfolio returns to its exact target allocation."""
    return rebalance_service.rebalance_all()
