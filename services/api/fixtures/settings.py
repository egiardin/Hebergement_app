"""Réglages des fixtures, lus dans l'environnement (aucun secret en dur).

Les valeurs par défaut visent l'exécution sur l'hôte, comme `seed.py` : PostgreSQL et
Stalwart sont joints via les ports publiés. `STALWART_RECOVERY_ADMIN` reprend le même
défaut que `docker-compose.yml` afin de pouvoir provisionner les comptes par script.
"""

from __future__ import annotations

import os
import urllib.parse

from cryptography.fernet import Fernet

from app.config import DATABASE_URL

# Mots de passe déterministes des boîtes de test (le corpus doit être rejouable).
MAILBOX_PASSWORD = os.environ.get("FIXTURE_MAILBOX_PASSWORD", "HotelTest123!")
CAPTURE_PASSWORD = os.environ.get("FIXTURE_CAPTURE_PASSWORD", "CaptureTest123!")

# Domaine de chaque hôtel : `*.localhost` en recette locale, domaine **public**
# en préproduction (ex. `hotel-pilote.pierre-ai.fr`). La **clé de collecte du
# site** (`site-<domaine-en-slug>`) et les **adresses des boîtes** en découlent :
# rattacher le domaine réel du site à l'hôtel pilote revient à poser ces deux
# variables avant `python -m fixtures prepare`.
HOTEL_A_DOMAIN = (os.environ.get("FIXTURE_HOTEL_A_DOMAIN") or "hotel-a.localhost").strip().lower()
HOTEL_B_DOMAIN = (os.environ.get("FIXTURE_HOTEL_B_DOMAIN") or "hotel-b.localhost").strip().lower()

# Session JMAP administrateur et session des boîtes, jointes depuis l'hôte.
ADMIN_SESSION_URL = os.environ.get(
    "STALWART_ADMIN_URL", "http://localhost:8090/jmap/session"
)
MAILBOX_SESSION_URL = os.environ.get(
    "STALWART_SESSION_URL", "http://localhost:8090/jmap/session"
)

# Compte de secours au format « utilisateur:motdepasse » (voir docker-compose.yml).
RECOVERY_ADMIN = os.environ.get("STALWART_RECOVERY_ADMIN", "recovery:RecoveryDev123!")

# --- Provisionnement du pilote public ---------------------------------------------
# Le pilote public ne partage **aucune** valeur de développement : les identifiants
# ci-dessous sont **exigés** (voir `pilot_env`), à la différence des fixtures
# locales qui assument leurs mots de passe de démonstration. Le domaine et le nom
# de l'hôtel fictif ne sont pas des secrets : ils gardent un défaut aligné sur la
# recette `pierre-ai.fr`.
PILOT_DOMAIN = (os.environ.get("PILOT_DOMAIN") or "hotel-pilote.pierre-ai.fr").strip().lower()
PILOT_HOTEL_NAME = (os.environ.get("PILOT_HOTEL_NAME") or "Hôtel Pilote").strip()
PILOT_REQUIRED = (
    "PILOT_ADMIN_EMAIL",
    "PILOT_ADMIN_PASSWORD",
    "PILOT_CLIENT_EMAIL",
    "PILOT_CLIENT_PASSWORD",
    "PILOT_MAILBOX_PASSWORD",
)


def pilot_env() -> dict[str, str]:
    """Identifiants propres au pilote, ou arrêt nommant précisément ce qui manque."""
    missing = [name for name in PILOT_REQUIRED if not (os.environ.get(name) or "").strip()]
    if missing:
        raise SystemExit(
            "Provisionnement du pilote : identifiants propres au pilote requis "
            "(aucun mot de passe de développement n'est réutilisé) — manquants : "
            + ", ".join(missing)
        )
    return {name: os.environ[name].strip() for name in PILOT_REQUIRED}


def mask_dsn(dsn: str) -> str:
    """Masque le mot de passe d'une chaîne de connexion avant toute journalisation."""
    parsed = urllib.parse.urlsplit(dsn)
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    userinfo = f"{parsed.username}:***@" if parsed.username else ""
    return urllib.parse.urlunsplit(parsed._replace(netloc=f"{userinfo}{host}"))


def recovery_credentials() -> tuple[str, str]:
    user, separator, password = RECOVERY_ADMIN.partition(":")
    if not user or not separator or not password:
        raise SystemExit(
            "STALWART_RECOVERY_ADMIN doit être au format « utilisateur:motdepasse »."
        )
    return user, password


def cipher() -> Fernet:
    key = os.environ.get("MAIL_CREDENTIALS_KEY")
    if not key:
        raise SystemExit(
            "MAIL_CREDENTIALS_KEY est requis pour chiffrer les identifiants des boîtes."
        )
    return Fernet(key.encode("ascii"))


__all__ = [
    "DATABASE_URL",
    "MAILBOX_PASSWORD",
    "CAPTURE_PASSWORD",
    "HOTEL_A_DOMAIN",
    "HOTEL_B_DOMAIN",
    "ADMIN_SESSION_URL",
    "MAILBOX_SESSION_URL",
    "PILOT_DOMAIN",
    "PILOT_HOTEL_NAME",
    "PILOT_REQUIRED",
    "mask_dsn",
    "pilot_env",
    "recovery_credentials",
    "cipher",
]
