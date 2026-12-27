from fastapi import APIRouter, Depends, HTTPException, status

from .. import db_rules, schemas
from ..deps import get_current_user
from ..services import alerts_service, targets_service

router = APIRouter(prefix="/targets", tags=["target allocations"])


@router.post("", response_model=schemas.TargetAllocationOut, status_code=status.HTTP_201_CREATED)
def set_target(body: schemas.TargetAllocationCreate, current_user: dict = Depends(get_current_user)):
    values = db_rules.check("Target_Allocations", {
        "target_percent": body.target_percent,
        "tolerance_percent": body.tolerance_percent,
    })
    try:
        row = targets_service.upsert_target(
            current_user["user_id"], body.sector_id, values["target_percent"], values["tolerance_percent"]
        )
    except targets_service.TargetTotalExceededError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    # Check the new/edited target right away, so an immediate breach alerts now.
    alerts_service.check_rebalance_for_user(current_user["user_id"])
    # upsert_target doesn't join sector_name; fetch the joined view for the response
    matches = [t for t in targets_service.list_targets(current_user["user_id"]) if t["target_id"] == row["target_id"]]
    return matches[0]


@router.get("", response_model=list[schemas.TargetAllocationOut])
def list_my_targets(current_user: dict = Depends(get_current_user)):
    return targets_service.list_targets(current_user["user_id"])


@router.delete("/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_target(target_id: int, current_user: dict = Depends(get_current_user)):
    deleted = targets_service.delete_target(current_user["user_id"], target_id)
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such target for this user")
