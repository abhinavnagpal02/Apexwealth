from fastapi import APIRouter, Depends

from .. import schemas
from ..deps import get_current_user
from ..services import market_service

router = APIRouter(tags=["market data"])


@router.get("/sectors", response_model=list[schemas.SectorOut])
def list_sectors(_: dict = Depends(get_current_user)):
    return market_service.list_sectors()


@router.get("/stocks", response_model=list[schemas.StockOut])
def list_stocks(_: dict = Depends(get_current_user)):
    return market_service.list_stocks()


@router.get("/stocks/live", response_model=list[schemas.StockLiveOut])
def list_stocks_live(_: dict = Depends(get_current_user)):
    return market_service.list_stocks_live()
