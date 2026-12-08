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

# Rétention de la Corbeille et des Indésirables (T15). Valeur par défaut alignée
# sur celle mesurée de Stalwart 1.2.4 (`expungeTrashAfter` = 2 592 000 000 ms =
# 30 j) — et identique au comportement Gmail. Elle n'est qu'**indicative** : la
# purge réelle est faite par Stalwart, l'API ne l'anticipe pas.
MAIL_RETENTION_DAYS = _int_env("MAIL_RETENTION_DAYS", 30)
# Cadence de la tâche de fond qui réveille les fils « En attente » (T15).
MAIL_SNOOZE_POLL_SECONDS = _int_env("MAIL_SNOOZE_POLL_SECONDS", 60)
