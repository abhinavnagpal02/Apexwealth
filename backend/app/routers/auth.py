from fastapi import APIRouter, Depends, HTTPException, status

from .. import db_rules, schemas
from ..deps import get_current_user
from ..security import create_access_token
from ..services import users_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
def register(body: schemas.UserRegister):
    """Creates the account only — no token is issued. The user must then
    log in through /auth/login like any returning user."""
    user = db_rules.check("Users", {"username": body.username, "full_name": body.full_name})
    try:
        return users_service.create_user(user["username"], body.password, user["full_name"])
    except users_service.UsernameTakenError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))


@router.post("/login", response_model=schemas.TokenOut)
def login(body: schemas.UserLogin):
    user = users_service.authenticate_user(body.username, body.password)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    token = create_access_token(user["user_id"], user["username"])
    return {"access_token": token, "user": user}


@router.get("/me", response_model=schemas.UserOut)
def me(current_user: dict = Depends(get_current_user)):
    return current_user
