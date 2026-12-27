"""Password hashing and JWT issuing/verification."""
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from . import config


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


def create_access_token(user_id: int, username: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=config.JWT_EXPIRE_MINUTES)
    payload = {"sub": str(user_id), "username": username, "exp": expire}
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    # Raises jwt.PyJWTError on any failure (expired, bad signature, malformed) —
    # callers (see app/deps.py) turn that into a 401.
    return jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
