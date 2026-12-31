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
from app.services.stalwart_admin import DEFAULT_RELAY_NAME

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

# **Liste des boîtes du pilote** — je choisis les adresses, le domaine de l'hôtel
# est appliqué automatiquement. Format « adresse[:Nom affiché], ... » (voir
# `dataset.parse_mailboxes`). Le pilote fonctionne avec cette liste, sans
# `contact@` : la recette démarre sur `reservation@` et `direction@`.
PILOT_MAILBOXES = (
    os.environ.get("PILOT_MAILBOXES") or "reservation:Réception,direction:Direction"
).strip()

PILOT_REQUIRED = (
    "PILOT_ADMIN_EMAIL",
    "PILOT_ADMIN_PASSWORD",
    "PILOT_CLIENT_EMAIL",
    "PILOT_CLIENT_PASSWORD",
    "PILOT_MAILBOX_PASSWORD",
)

# --- Raccordement du super-admin à l'organisation Pierre ---------------------------
# Le login **déployé** (super-admin) est rattaché à l'**organisation Pierre** — une
# organisation ordinaire — et à **sa** boîte explicite par la commande
# `fixtures admin`. Rien n'est **automatique** : la commande rattache un compte
# **existant** et un rejeu préserve mot de passe, rôle global et boîtes déjà
# attribuées (jamais réécrits). Le domaine et le nom de Pierre ne sont pas des
# secrets (défauts alignés sur la recette `pierre-ai.fr`) ; le **login** et
# l'**adresse de sa boîte**, eux, sont exigés pour ne rien deviner.
PIERRE_ORG_NAME = (os.environ.get("PIERRE_ORG_NAME") or "Pierre").strip()
PIERRE_DOMAIN = (os.environ.get("PIERRE_DOMAIN") or "pierre-ai.fr").strip().lower()
PIERRE_PLAN = (os.environ.get("PIERRE_PLAN") or "heberge").strip()

PIERRE_REQUIRED = ("PIERRE_ADMIN_EMAIL", "PIERRE_ADMIN_MAILBOX")

# --- Relais sortant Stalwart → prestataire SMTP externe ---------------------------
# Le port **587 interne** ne couvre que Pierre → Stalwart (soumission). Le trajet
# **Stalwart → boîte externe** passe par un relais sortant authentifié, décrit
# ici. **Aucun secret dans le dépôt** : le mot de passe est lu par Stalwart dans
# **sa propre** variable d'environnement (`RELAY_PASSWORD_VAR`), renseignée au
# déploiement. Si `RELAY_HOST` est vide, le provisionnement **ne touche pas** à la
# route par défaut (résolution MX directe).
RELAY_HOST = (os.environ.get("PREPROD_RELAY_HOST") or "").strip()
RELAY_PORT = int(os.environ.get("PREPROD_RELAY_PORT") or "587")
RELAY_IMPLICIT_TLS = (os.environ.get("PREPROD_RELAY_IMPLICIT_TLS") or "false").strip().lower() in (
    "1",
    "true",
    "yes",
)
RELAY_USER = (os.environ.get("PREPROD_RELAY_USER") or "").strip()
RELAY_PASSWORD_VAR = (
    os.environ.get("PREPROD_RELAY_PASSWORD_VAR") or "PIERRE_RELAY_PASSWORD"
).strip()
RELAY_NAME = (
    os.environ.get("PREPROD_RELAY_NAME") or DEFAULT_RELAY_NAME
).strip()

# **Activation du relais Brevo** — distincte de `INVITE_SENDER_DOMAINS` (voir
# `app.mailer`) : la seconde ne limite que le **choix de l'expéditeur** des
# invitations, celle-ci énumère les **domaines dont le courrier distant** passe par
# le relais sortant. Le relais n'est sélectionné que pour un expéditeur
# **authentifié côté serveur** (`source == 'authenticated'`) dont le domaine
# d'**enveloppe** figure dans cette liste ; la remise **locale** reste prioritaire
# et tout autre cas garde la règle sortante précédente (route MX directe par
# défaut). Vide = aucune activation : un relais configuré sans domaine activé
# **arrête** l'opérateur (voir `relay_env`).
RELAY_DOMAINS = tuple(
    part.strip().lower()
    for part in (os.environ.get("PREPROD_RELAY_DOMAINS") or "").split(",")
    if part.strip()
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


def pierre_env() -> dict[str, str]:
    """Login déployé du super-admin et adresse de sa boîte, ou arrêt nommant ce qui manque.

    La commande `fixtures admin` **rattache un compte existant** : on exige donc
    explicitement **quel** login rattacher et **quelle** boîte lui attribuer,
    plutôt que de deviner (aucune valeur n'est fabriquée).
    """
    missing = [name for name in PIERRE_REQUIRED if not (os.environ.get(name) or "").strip()]
    if missing:
        raise SystemExit(
            "Raccordement du super-admin à l'organisation Pierre : identifiants requis "
            "(le login déployé et l'adresse de sa boîte) — manquants : "
            + ", ".join(missing)
        )
    return {name: os.environ[name].strip() for name in PIERRE_REQUIRED}


def relay_env() -> dict[str, object] | None:
    """Configuration du **relais sortant** Stalwart → prestataire externe.

    Renvoie `None` quand aucun relais n'est demandé (`RELAY_HOST` vide) : la
    recette locale tourne alors sans relais, route MX par défaut intacte. Dès
    qu'un hôte est renseigné, le relais **doit** être complet : un relais
    configuré sans identifiants **ou sans domaine activé** (`RELAY_DOMAINS`,
    `PREPROD_RELAY_DOMAINS`) **arrête** l'opérateur maintenant, avec le nom de ce
    qui manque, plutôt que de déclarer une route inutilisable ou d'envoyer **tout**
    le courrier distant au relais.

    Le mot de passe lui-même n'est **jamais** lu ici : seul le **nom** de la
    variable d'environnement de Stalwart est transmis (`password_var`), et
    Compose l'injecte dans le conteneur Stalwart sous **ce même** nom.
    """
    if not RELAY_HOST:
        return None
    missing: list[str] = []
    if not RELAY_USER:
        missing.append("PREPROD_RELAY_USER")
    if not RELAY_PASSWORD_VAR:
        missing.append("PREPROD_RELAY_PASSWORD_VAR (nom de la variable du secret)")
    if not RELAY_DOMAINS:
        missing.append("PREPROD_RELAY_DOMAINS (domaines dont le courrier passe par le relais)")
    if missing:
        raise SystemExit(
            f"Relais sortant configuré ({RELAY_HOST}) mais identifiants manquants — "
            "manquants : " + ", ".join(missing)
        )
    return {
        "host": RELAY_HOST,
        "port": RELAY_PORT,
        "user": RELAY_USER,
        "password_var": RELAY_PASSWORD_VAR,
        "name": RELAY_NAME,
        "implicit_tls": RELAY_IMPLICIT_TLS,
        "domains": RELAY_DOMAINS,
    }


def new_mailbox_password() -> str:
    """Mot de passe attribué à une boîte **nouvelle** (commande `fixtures mailboxes`).

    Réutilise `PILOT_MAILBOX_PASSWORD` : la boîte créée à la main partage le
    secret de provisionnement du pilote, comme les boîtes initiales. Une boîte
    **déjà** en service n'est **jamais** touchée (voir `ensure_hotel_mailboxes`).
    """
    value = (os.environ.get("PILOT_MAILBOX_PASSWORD") or "").strip()
    if not value:
        raise SystemExit(
            "PILOT_MAILBOX_PASSWORD est requis pour créer une boîte."
        )
    return value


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
    "PILOT_MAILBOXES",
    "PILOT_REQUIRED",
    "PIERRE_ORG_NAME",
    "PIERRE_DOMAIN",
    "PIERRE_PLAN",
    "PIERRE_REQUIRED",
    "RELAY_HOST",
    "RELAY_PORT",
    "RELAY_IMPLICIT_TLS",
    "RELAY_USER",
    "RELAY_PASSWORD_VAR",
    "RELAY_NAME",
    "RELAY_DOMAINS",
    "mask_dsn",
    "pilot_env",
    "pierre_env",
    "relay_env",
    "new_mailbox_password",
    "recovery_credentials",
    "cipher",
]
