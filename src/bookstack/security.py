from datetime import timedelta

import bcrypt
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import Role, User, utcnow

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:  # bcrypt 5 rejects inputs over 72 bytes
        return False


def create_token(user: User) -> str:
    exp = utcnow() + timedelta(minutes=get_settings().jwt_expiry_minutes)
    return jwt.encode({"sub": str(user.id), "exp": exp}, get_settings().jwt_secret, algorithm="HS256")


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
) -> User:
    unauthorized = HTTPException(401, "Missing or invalid token", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    try:
        claims = jwt.decode(
            credentials.credentials, get_settings().jwt_secret, algorithms=["HS256"],
            options={"require": ["exp", "sub"]},
        )
        user = db.get(User, int(claims["sub"]))
    except (jwt.InvalidTokenError, ValueError):
        raise unauthorized
    # Role and active flag come from the database, so changes apply immediately.
    if user is None or not user.is_active:
        raise unauthorized
    db.commit()  # end the read transaction before any locking work
    return user


def require_staff(user: User = Depends(current_user)) -> User:
    if user.role != Role.STAFF:
        raise HTTPException(403, "Library staff only")
    return user


def require_student(user: User = Depends(current_user)) -> User:
    if user.role != Role.STUDENT:
        raise HTTPException(403, "Students only")
    return user
