"""Dépendances FastAPI : dépôt PostgreSQL, session courante et contrôle des droits.

Toute vérification d'accès est **centralisée ici** : chaque route protégée
déclare la permission qu'elle exige, et la session (utilisateur, hôtel, droits)
est reconstruite depuis la base à **chaque** requête — jamais depuis le jeton
seul. Un droit retiré, un compte désactivé ou une session révoquée prennent donc
effet immédiatement, y compris pour une session déjà ouverte.
"""
import httpx
from cryptography.fernet import Fernet
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import access
from .config import MAIL_CREDENTIALS_KEY, STALWART_ADMIN_URL, STALWART_RECOVERY_ADMIN
from .db import PgRepo, get_connection
from .security import decode_token, session_epoch
from .services.stalwart_admin import StalwartAdmin

bearer_scheme = HTTPBearer(auto_error=False)

PASSWORD_FIELDS = {"password_hash"}
# Champs internes ajoutés à la session : jamais renvoyés par l'API.
INTERNAL_FIELDS = {"impersonating", "permissions", "hotel_admin", "platform_admin"}


def access_expired(user) -> bool:
    """Le compte a une **échéance d'accès** franchie (collaborateur externe).

    `access_expires_at` nul = accès sans terme (salariés, admins, historiques).
    Une échéance passée refuse la connexion **et** toute requête d'une session
    déjà ouverte : le contrôle s'appuie sur l'état lu en base à chaque requête.
    """
    expires_at = (user or {}).get("access_expires_at")
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc)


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


def _granted_permissions(repo, user_id: int) -> list[str]:
    """Droits explicites d'un membre. Un dépôt sans cette capacité (appels
    techniques, anciens doubles de test) est traité comme « aucun droit stocké »."""
    reader = getattr(repo, "list_user_permissions", None)
    if reader is None:
        return []
    return list(reader(user_id) or [])


def get_current_user(
    payload: dict = Depends(get_token_payload),
    repo: PgRepo = Depends(get_repo),
) -> dict:
    """Reconstruit la session depuis le JWT **et la base**.

    Refuse un jeton dont la portée de session ne correspond plus (accès révoqué)
    ou dont le compte a été désactivé : la vérification s'appuie sur un état lu
    en base, pas sur le contenu du jeton.
    """
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Jeton invalide ou expiré.")

    user = repo.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Utilisateur introuvable.")

    if (user.get("status") or access.STATUS_ACTIVE) != access.STATUS_ACTIVE:
        raise HTTPException(status_code=401, detail="Ce compte a été désactivé.")

    # Échéance d'accès (collaborateur externe) : refusée **même pour une session
    # déjà ouverte**, l'état étant relu en base à chaque requête. Le compte, ses
    # boîtes et son historique restent conservés.
    if access_expired(user):
        raise HTTPException(
            status_code=401, detail="Ton accès a expiré. Contacte ton hôtel."
        )

    impersonating = bool(payload.get("impersonating"))
    # Une session d'assistance est un jeton de l'admin Pierre borné à un hôtel :
    # la portée de session est celle de l'admin, pas celle d'un membre de l'hôtel.
    if not impersonating and session_epoch(user) != int(payload.get("epoch") or 1):
        raise HTTPException(status_code=401, detail="Session révoquée. Reconnecte-toi.")

    user = {k: v for k, v in user.items() if k not in PASSWORD_FIELDS}
    scoped_org_id = payload.get("org_id")

    if scoped_org_id is not None:
        user["org_id"] = scoped_org_id

    if (impersonating or user.get("org_id") is not None) and scoped_org_id is not None:
        if impersonating:
            org = repo.get_org(scoped_org_id)
            if org is not None:
                user["org_name"] = org["name"]
                user["domain"] = org["domain"]
                user["plan"] = org["plan"]

    user["impersonating"] = impersonating
    user["org_role"] = user.get("org_role") or access.ORG_ROLE_MEMBER
    # Assumer le rôle d'admin d'hôtel sur le seul hôtel ouvert en assistance.
    if impersonating:
        user["org_role"] = access.ORG_ROLE_ADMIN
    user["permissions"] = access.permissions_for(user, _granted_permissions(repo, user_id))
    user["hotel_admin"] = access.can_manage_hotel(user)
    user["platform_admin"] = access.is_platform_admin(user)
    return user


def require_permission(permission: str):
    """Garde paramétrée : la route déclare la permission qu'elle exige."""

    def dependency(user: dict = Depends(get_current_user)) -> dict:
        if not access.has_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ton accès ne couvre pas cette fonction.",
            )
        return user

    return dependency


def require_platform_admin(user: dict = Depends(get_current_user)) -> dict:
    """Admin Pierre en session normale : refuse toute session d'assistance."""
    if not access.is_platform_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès réservé à l'administration Pierre.",
        )
    return user


# Compatibilité : ancien nom de la garde d'administration globale.
require_admin = require_platform_admin


def require_hotel_manage(user: dict = Depends(get_current_user)) -> dict:
    """« Gérer mon hôtel » : admin d'hôtel, admin Pierre ou assistance bornée."""
    if not access.can_manage_hotel(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Gestion de l'hôtel réservée à son administrateur.",
        )
    return user


def hotel_scope(user: dict, org_id: int | None) -> int:
    """Hôtel sur lequel porte une action de gestion.

    - admin d'hôtel / assistance : son seul hôtel (le paramètre, s'il est fourni,
      doit correspondre — sinon 403) ;
    - admin Pierre : l'hôtel doit être explicitement choisi.
    """
    if access.is_platform_admin(user):
        if org_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Choisis l'hôtel à administrer (paramètre 'org_id').",
            )
        return org_id

    own_org_id = user.get("org_id")
    if own_org_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Aucun hôtel n'est rattaché à ta session.",
        )
    if org_id is not None and org_id != own_org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cette action est bornée à ton hôtel.",
        )
    return own_org_id


def get_db():
    """Fournit une connexion PostgreSQL brute (cycle de vie par requête)."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def get_mail_cipher() -> Fernet:
    """Fournit le chiffrement des identifiants de boîte (clé Fernet de l'environnement).

    Sans clé configurée, la création/activation d'une boîte est refusée en **503** :
    l'application n'écrit **jamais** d'identifiant en clair.
    """
    if not MAIL_CREDENTIALS_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La clé de chiffrement de la messagerie est indisponible.",
        )
    try:
        return Fernet(MAIL_CREDENTIALS_KEY.encode("ascii"))
    except (ValueError, UnicodeError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="La clé de chiffrement de la messagerie est invalide.",
        )


@asynccontextmanager
async def stalwart_provisioner():
    """Client d'**administration Stalwart** (provisionnement des boîtes), utilisable
    directement (hors injection FastAPI) par les routes qui ne créent une boîte
    *que* dans certains cas — l'accès à Stalwart est alors résolu **à la demande**.

    Sans compte administrateur configuré, la gestion des boîtes est refusée en
    **503** (aucun secret n'est écrit en dur). Le client HTTP est fermé à la
    sortie du contexte.
    """
    user, separator, password = (STALWART_RECOVERY_ADMIN or "").partition(":")
    if not user or not separator or not password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="L'administration de la messagerie n'est pas configurée.",
        )
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=5.0), trust_env=False
    ) as http:
        yield StalwartAdmin(http, user, password, STALWART_ADMIN_URL)


async def get_provisioner():
    """Fournit un client d'**administration Stalwart** (provisionnement des boîtes).

    Le client parle à l'API de gestion avec le compte administrateur de
    l'environnement. Sans compte configuré, la gestion des boîtes est refusée en
    **503** (aucun secret n'est écrit en dur). Le client HTTP est fermé en fin de
    requête.
    """
    async with stalwart_provisioner() as provisioner:
        yield provisioner
