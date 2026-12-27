"""Validations partagées (adresse e-mail, mot de passe, domaine) — évite la
duplication entre l'administration Pierre, la gestion d'hôtel et l'acceptation
d'invitation.
"""
import re

# Adresse e-mail suffisamment stricte pour un login Workspace (pas de RFC complète).
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Nom d'hôte (domaine d'organisation) : étiquettes alphanumériques séparées par
# des points, sans schéma, chemin ni espace. Volontairement strict — c'est la clé
# d'unicité d'une organisation.
DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

PASSWORD_MIN_LENGTH = 8


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def email_error(value: str) -> str | None:
    if not EMAIL_PATTERN.match(value or ""):
        return "L’adresse e-mail est invalide."
    return None


def normalize_domain(value: str) -> str:
    """Minuscules, sans schéma ni barre finale : `https://Hôtel-A.fr/` → `hotel-a.fr`."""
    domain = (value or "").strip().lower()
    for prefix in ("https://", "http://"):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    return domain.rstrip("/")


def domain_error(value: str) -> str | None:
    if not DOMAIN_PATTERN.match(value or ""):
        return "Le domaine est invalide (ex. hotel-a.fr)."
    return None


def password_error(value: str) -> str | None:
    if not value or len(value) < PASSWORD_MIN_LENGTH:
        return f"Le mot de passe doit faire au moins {PASSWORD_MIN_LENGTH} caractères."
    return None
