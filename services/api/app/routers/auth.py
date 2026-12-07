"""Section 1 — Auth & Contexte."""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from ..db import PgRepo
from ..deps import get_current_user, get_repo
from ..security import create_access_token, verify_password

router = APIRouter()


class LoginRequest(BaseModel):
    email: str
    password: str


def public_user(user: dict) -> dict:
    """Ne renvoie que les champs exposés par le contrat API (jamais le hash)."""
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "full_name": user.get("full_name"),
        "role": user.get("role"),
        "org_id": user.get("org_id"),
        "org_name": user.get("org_name"),
        "domain": user.get("domain"),
        "plan": user.get("plan"),
    }


@router.post("/login")
def login(body: LoginRequest, repo: PgRepo = Depends(get_repo)):
    user = repo.get_user_by_email(body.email)
    if user is None or not verify_password(body.password, user.get("password_hash", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email ou mot de passe incorrect.",
        )

    token = create_access_token(user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": public_user(user),
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    data = public_user(user)
    data["impersonating"] = bool(user.get("impersonating"))
    return data
