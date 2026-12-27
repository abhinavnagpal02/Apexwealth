from fastapi import APIRouter, Depends

from .. import schemas
from ..deps import get_current_user
from ..services import alerts_service

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("", response_model=list[schemas.AlertOut])
def list_my_alerts(current_user: dict = Depends(get_current_user)):
    return alerts_service.list_alerts(current_user["user_id"])


@router.get("/unseen", response_model=list[schemas.AlertOut])
def list_my_unseen_alerts(current_user: dict = Depends(get_current_user)):
    """Alerts the user hasn't dismissed yet — polled by the frontend pop-up."""
    return alerts_service.list_alerts(current_user["user_id"], unseen_only=True)


@router.post("/seen")
def mark_alerts_seen(body: schemas.AlertsSeenIn, current_user: dict = Depends(get_current_user)):
    return {"updated": alerts_service.mark_seen(current_user["user_id"], body.alert_ids)}
