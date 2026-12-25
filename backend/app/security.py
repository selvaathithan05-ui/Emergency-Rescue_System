from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import get_db
from app.models import Ambulance, User

ALGORITHM = "HS256"
MAX_PASSWORD_BYTES = 72
ALLOWED_WS_ROLES = frozenset({"admin", "operator", "driver"})
password_context = CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__truncate_error=True)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


def validate_password_bytes(password: str) -> str:
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must not exceed {MAX_PASSWORD_BYTES} UTF-8 bytes")
    return password


def hash_password(password: str) -> str:
    validate_password_bytes(password)
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return False
    return password_context.verify(password, password_hash)


def create_access_token(user: User):
    expires = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    return jwt.encode({"sub": str(user.id), "role": user.role, "exp": expires}, settings.secret_key, algorithm=ALGORITHM)


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    unauthorized = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token")
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
        user_id = int(payload.get("sub", ""))
    except (JWTError, ValueError):
        raise unauthorized
    user = db.get(User, user_id)
    if user is None:
        raise unauthorized
    return user


def get_driver_ambulance(db: Session, user: User) -> Ambulance | None:
    """Resolve the single ambulance explicitly owned by an authenticated driver user."""
    if user.role != "driver":
        return None
    return db.query(Ambulance).filter(Ambulance.driver_user_id == user.id).first()


def authenticate_websocket_user(token: str | None, db: Session) -> tuple[User, int | None, float | None] | None:
    """Validate a WebSocket JWT against an existing authorized DB user."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
        user_id = int(payload.get("sub", ""))
    except (JWTError, ValueError, TypeError):
        return None
    user = db.get(User, user_id)
    if user is None or user.role not in ALLOWED_WS_ROLES:
        return None
    ambulance = get_driver_ambulance(db, user)
    ambulance_id = ambulance.id if ambulance else None
    exp_raw = payload.get("exp")
    exp = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
    return user, ambulance_id, exp


def require_roles(*roles):
    def role_dependency(user: User = Depends(get_current_user)):
        if user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role permissions")
        return user

    return role_dependency
