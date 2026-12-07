"""Hachage de mots de passe (passlib) et émission/vérification des JWT (PyJWT)."""
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from passlib.context import CryptContext

from .config import (
    IMPERSONATION_EXPIRE_MINUTES,
    JWT_ALGORITHM,
    JWT_EXPIRE_MINUTES,
    JWT_SECRET,
)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(plain_password: str) -> str:
    return pwd_context.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return pwd_context.verify(plain_password, password_hash)
    except Exception:
        # Hash corrompu / schéma inconnu : on refuse proprement l'authentification.
        return False


def create_access_token(
    user: dict,
    org_id: Optional[int] = None,
    impersonating: bool = False,
    expires_minutes: Optional[int] = None,
) -> str:
    """Génère un JWT. `org_id`/`impersonating` permettent de scoper le jeton (admin)."""
    minutes = expires_minutes or JWT_EXPIRE_MINUTES
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user["id"]),
        "email": user.get("email"),
        "role": user.get("role", "client"),
        "org_id": org_id if org_id is not None else user.get("org_id"),
        "impersonating": bool(impersonating),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=minutes)).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    """Décode et valide un JWT. Lève jwt.InvalidTokenError si invalide/expiré."""
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])


def impersonation_expires_minutes() -> int:
    return IMPERSONATION_EXPIRE_MINUTES
