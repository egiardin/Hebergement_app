"""Configuration de l'API, lue depuis l'environnement (aucune valeur secrète en dur)."""
import os


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Connexion PostgreSQL (même variable que le collecteur).
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://admin:supersecret_local@localhost:5432/hebergeur_ia",
)

# Signature des JWT (à surcharger via l'environnement en production).
JWT_SECRET = os.environ.get("JWT_SECRET", "dev-insecure-secret-change-me-please-32bytes")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = _int_env("JWT_EXPIRE_MINUTES", 720)
# Jeton d'impersonation volontairement plus court.
IMPERSONATION_EXPIRE_MINUTES = _int_env("IMPERSONATION_EXPIRE_MINUTES", 60)

# Pièces jointes de la messagerie (T12). La borne par fichier reprend la limite
# mesurée de Stalwart 1.2.4 (`maxSizeUpload`) ; la borne totale couvre le
# transport (relais SMTP), qui refuse un message trop volumineux. Surchargeables
# par l'environnement sans toucher au code.
MAIL_MAX_ATTACHMENT_BYTES = _int_env("MAIL_MAX_ATTACHMENT_BYTES", 50_000_000)
MAIL_MAX_ATTACHMENTS_BYTES = _int_env("MAIL_MAX_ATTACHMENTS_BYTES", 50_000_000)
