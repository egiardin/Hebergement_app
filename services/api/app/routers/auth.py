"""Section 1 — Auth & Contexte.

La connexion reste e-mail + mot de passe. La réponse décrit le **contexte**
effectif de la personne (rôle d'hôtel, permissions, modules autorisés, page
d'arrivée) : le menu de l'interface n'est qu'une **représentation** de ces
droits, décidés côté serveur.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from .. import access
from ..db import PgRepo
from ..deps import access_expired, get_current_user, get_repo
from ..security import create_access_token, verify_password

router = APIRouter()


class LoginRequest(BaseModel):
    email: str
    password: str


def session_user(repo, user: dict) -> dict:
    """Complète un enregistrement `users` avec ses droits résolus (hors requête HTTP).

    Utilisé à la connexion et à l'acceptation d'invitation, là où l'on n'a pas de
    session déjà construite : mêmes règles que `deps.get_current_user`.
    """
    current = dict(user)
    current["impersonating"] = False
    current.setdefault("org_role", access.ORG_ROLE_MEMBER)
    reader = getattr(repo, "list_user_permissions", None)
    granted = list(reader(current["id"]) or []) if reader else []
    current["permissions"] = access.permissions_for(current, granted)
    current["hotel_admin"] = access.can_manage_hotel(current)
    current["platform_admin"] = access.is_platform_admin(current)
    return current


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
        "org_role": user.get("org_role"),
        "status": user.get("status"),
        "permissions": list(user.get("permissions") or []),
        "modules": access.modules_for(user),
        "landing": access.landing_path(user),
        "hotel_admin": bool(user.get("hotel_admin")),
        "platform_admin": bool(user.get("platform_admin")),
        "impersonating": bool(user.get("impersonating")),
        # Échéance d'accès d'un **collaborateur externe** (`null` = sans terme) :
        # le client s'en sert pour ne **pas** servir de données hors connexion
        # après l'échéance, même session ouverte (le serveur reste la référence).
        "access_expires_at": user.get("access_expires_at"),
    }


@router.post("/login")
def login(body: LoginRequest, repo: PgRepo = Depends(get_repo)):
    user = repo.get_user_by_email(body.email)
    if user is None or not verify_password(body.password, user.get("password_hash", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email ou mot de passe incorrect.",
        )
    if (user.get("status") or access.STATUS_ACTIVE) != access.STATUS_ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ce compte a été désactivé.",
        )
    # Collaborateur externe à l'échéance : la connexion est refusée (compte,
    # boîtes et historique conservés). Le même contrôle protège les sessions
    # déjà ouvertes (voir `deps.get_current_user`).
    if access_expired(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ton accès a expiré. Contacte ton hôtel.",
        )

    token = create_access_token(user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": public_user(session_user(repo, user)),
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return public_user(user)
