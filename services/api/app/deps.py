"""Dépendances FastAPI : dépôt PostgreSQL, utilisateur courant, garde admin."""
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .db import PgRepo, get_connection
from .security import decode_token

bearer_scheme = HTTPBearer(auto_error=False)

PASSWORD_FIELDS = {"password_hash"}


def get_repo():
    """Fournit un dépôt lié à une connexion PostgreSQL (cycle de vie par requête)."""
    conn = get_connection()
    try:
        yield PgRepo(conn)
    finally:
        conn.close()


def get_token_payload(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentification requise.",
        )
    try:
        return decode_token(credentials.credentials)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Jeton invalide ou expiré.",
        )


def get_current_user(
    payload: dict = Depends(get_token_payload),
    repo: PgRepo = Depends(get_repo),
) -> dict:
    """Reconstruit l'utilisateur depuis le JWT, en appliquant un éventuel scope d'impersonation."""
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Jeton invalide ou expiré.")

    user = repo.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Utilisateur introuvable.")

    user = {k: v for k, v in user.items() if k not in PASSWORD_FIELDS}
    impersonating = bool(payload.get("impersonating"))
    scoped_org_id = payload.get("org_id")

    if scoped_org_id is not None:
        user["org_id"] = scoped_org_id

    if impersonating and scoped_org_id is not None:
        org = repo.get_org(scoped_org_id)
        if org is not None:
            user["org_name"] = org["name"]
            user["domain"] = org["domain"]
            user["plan"] = org["plan"]

    user["impersonating"] = impersonating
    return user


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès réservé à l'administrateur.",
        )
    return user

def get_db():
    """Fournit une connexion PostgreSQL brute (cycle de vie par requête)."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()