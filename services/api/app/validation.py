"""Validations partagées (adresse e-mail, mot de passe) — évite la duplication
entre l'administration Pierre, la gestion d'hôtel et l'acceptation d'invitation.
"""
import re

# Adresse e-mail suffisamment stricte pour un login Workspace (pas de RFC complète).
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

PASSWORD_MIN_LENGTH = 8


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def email_error(value: str) -> str | None:
    if not EMAIL_PATTERN.match(value or ""):
        return "L’adresse e-mail est invalide."
    return None


def password_error(value: str) -> str | None:
    if not value or len(value) < PASSWORD_MIN_LENGTH:
        return f"Le mot de passe doit faire au moins {PASSWORD_MIN_LENGTH} caractères."
    return None
