from fastapi import APIRouter, Depends, HTTPException, status

from .. import db_rules, schemas
from ..deps import get_current_user
from ..services import alerts_service, orders_service

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("", response_model=schemas.OrderOut, status_code=status.HTTP_201_CREATED)
def place_order(body: schemas.OrderCreate, current_user: dict = Depends(get_current_user)):
    db_rules.check("Orders", {"order_type": body.order_type, "quantity": body.quantity})
    try:
        result = orders_service.place_order(
            current_user["user_id"], body.stock_id, body.order_type, body.quantity
        )
    except orders_service.StockNotFoundError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e))

    order = result["order"]

    # A REJECTED order is a valid, persisted outcome (insufficient funds /
    # insufficient shares) — surface it as 201 with the order record rather
    # than a generic error, so the frontend can show "order rejected: ...".
    if order["status"] == "REJECTED":
        reason = (
            "Insufficient cash balance"
            if body.order_type == "BUY"
            else "Insufficient shares held"
        )
        order["reason"] = reason
    else:
        # Trade executed -> every sector's share of the invested value moved;
        # check them all and log alerts for any now outside tolerance.
        alerts_service.check_rebalance_for_user(current_user["user_id"])

    return order


@router.post("/preview", response_model=schemas.OrderPreviewOut)
def preview_order(body: schemas.OrderCreate, current_user: dict = Depends(get_current_user)):
    """Dry run used by the frontend to warn before a trade that would push a
    sector outside the user's target allocation. Writes nothing."""
    db_rules.check("Orders", {"order_type": body.order_type, "quantity": body.quantity})
    try:
        return orders_service.preview_order(
            current_user["user_id"], body.stock_id, body.order_type, body.quantity
        )
    except orders_service.StockNotFoundError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e))


@router.get("", response_model=list[schemas.OrderOut])
def list_my_orders(current_user: dict = Depends(get_current_user)):
    return orders_service.list_orders(current_user["user_id"])
