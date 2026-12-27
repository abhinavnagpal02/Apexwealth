from fastapi import APIRouter

from .. import db_rules

router = APIRouter(prefix="/schema", tags=["schema"])


@router.get("/rules")
def get_rules():
    """Column rules read live from MySQL ({table: {column: rule}}). The
    frontend applies them to its form fields, so schema edits show up there."""
    return {"version": db_rules.version(), "tables": db_rules.rules()}
