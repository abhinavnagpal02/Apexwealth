from fastapi import APIRouter, Depends

from .. import schemas
from ..deps import get_current_user
from ..services import portfolio_service, rebalance_service

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


@router.get("/holdings", response_model=list[schemas.HoldingOut])
def get_holdings(current_user: dict = Depends(get_current_user)):
    return portfolio_service.get_holdings(current_user["user_id"])


@router.get("/summary", response_model=schemas.PortfolioSummaryOut)
def get_summary(current_user: dict = Depends(get_current_user)):
    return portfolio_service.get_portfolio_summary(current_user["user_id"])


@router.get("/performance", response_model=schemas.PerformanceOut)
def get_performance(current_user: dict = Depends(get_current_user)):
    return portfolio_service.get_performance(current_user["user_id"])


@router.get("/rebalance-suggestions", response_model=schemas.RebalanceSuggestionsOut)
def get_rebalance_suggestions(current_user: dict = Depends(get_current_user)):
    """Suggested BUY/SELL orders to bring each sector back to its target."""
    return portfolio_service.get_rebalance_suggestions(current_user["user_id"])


@router.post("/rebalance", response_model=list[schemas.OrderOut])
def rebalance_my_portfolio(current_user: dict = Depends(get_current_user)):
    """Place the suggested trades for the current user, recalculated at
    current prices, as real orders. Returns the orders placed."""
    return rebalance_service.rebalance_user(current_user["user_id"])
