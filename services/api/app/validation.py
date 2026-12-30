"""Validations partagées (adresse e-mail, mot de passe, domaine) — évite la
duplication entre l'administration Pierre, la gestion d'hôtel et l'acceptation
d'invitation.
"""
import re
import unicodedata

# Adresse e-mail suffisamment stricte pour un login Workspace (pas de RFC complète).
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Partie locale d'un login de salarié (« prenom.nom ») : minuscules, chiffres,
# points, tirets et soulignés ; ne commence ni ne finit par un séparateur.
LOGIN_LOCAL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")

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


def name_slug(value: str) -> str:
    """Fragment de nom normalisé pour un login : minuscules, sans accents, les
    espaces et apostrophes deviennent des tirets, les autres caractères non
    alphanumériques sont retirés (« Jean-Pierre » → `jean-pierre`, « O'Neil » →
    `o-neil`). Les tirets existants sont conservés."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    ascii_only = "".join(char for char in decomposed if not unicodedata.combining(char))
    spaced = re.sub(r"[\s'’]+", "-", ascii_only.lower())
    return re.sub(r"[^a-z0-9-]", "", spaced).strip("-")


def login_local_part(first_name: str, last_name: str) -> str:
    """`prenom.nom` à partir des deux champs, chacun normalisé (accents, noms
    composés). Renvoie une chaîne vide si les deux sont vides."""
    parts = [part for part in (name_slug(first_name), name_slug(last_name)) if part]
    return ".".join(parts)


def login_local_error(value: str) -> str | None:
    if not LOGIN_LOCAL_PATTERN.match(value or ""):
        return (
            "Le login est invalide : minuscules, chiffres, points, tirets ou "
            "soulignés (ex. prenom.nom)."
        )
    return None


# Alias (partie locale) d'une boîte mail : minuscules, chiffres, points, tirets et
# soulignés, **1 à 64 caractères**. Le point sépare des groupes non vides : il est
# donc interdit au début, à la fin et répété (« a..b » refusé, « a.b » accepté).
MAILBOX_LOCAL_PATTERN = re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")
MAILBOX_LOCAL_MAX_LENGTH = 64


def normalize_mailbox_local(value: str) -> str:
    """Minuscules, sans espaces aux extrémités (le reste est refusé tel quel)."""
    return (value or "").strip().lower()


def mailbox_local_error(value: str) -> str | None:
    """Contrôle de l'alias avant toute réservation de quota ou appel Stalwart."""
    local = normalize_mailbox_local(value)
    if not local:
        return "Saisis un alias de boîte (ex. contact)."
    if len(local) > MAILBOX_LOCAL_MAX_LENGTH:
        return (
            f"L'alias de boîte ne peut pas dépasser {MAILBOX_LOCAL_MAX_LENGTH} caractères."
        )
    if not MAILBOX_LOCAL_PATTERN.match(local):
        return (
            "Alias invalide : lettres, chiffres, points, tirets ou soulignés, "
            "sans espace, sans @, sans point au début, à la fin ou répété."
        )
    return None
