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

# Fuseau par défaut du projet (Dashboard hôtelier V1). Sert à calculer les bornes
# de période « côté serveur » quand l'hôtel n'a pas de fuseau propre. Les messages
# de période affichés au directeur sont ainsi stables quel que soit le poste.
DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "Europe/Paris")

# Bornes de la collecte publique : taille maximale d'un lot d'événements et
# nombre maximal d'événements acceptés par minute et par site (débit borné).
DASHBOARD_MAX_BATCH = _int_env("DASHBOARD_MAX_BATCH", 50)
DASHBOARD_RATE_PER_MINUTE = _int_env("DASHBOARD_RATE_PER_MINUTE", 600)

# Photo de signature (Google Drive) — **organisation interne de Pierre**
# uniquement. L'organisation **éligible** est désignée explicitement par son
# identifiant (`0` = fonctionnalité absente : aucun réglage n'est exposé). La
# photo est un fichier d'un **dossier Drive privé dédié**, lu par une **identité
# de lecture autorisée** sur ce dossier ; l'API résout le fichier par son
# **identifiant Drive**. Aucune valeur en dur : tout vient de l'environnement
# (l'identité de lecture — un compte de service — reste un secret d'exécution).
SIGNATURE_PHOTO_ORG_ID = _int_env("SIGNATURE_PHOTO_ORG_ID", 0)
SIGNATURE_PHOTO_DRIVE_FOLDER_ID = os.environ.get("SIGNATURE_PHOTO_DRIVE_FOLDER_ID", "")
SIGNATURE_PHOTO_DRIVE_CREDENTIALS = os.environ.get("SIGNATURE_PHOTO_DRIVE_CREDENTIALS", "")
# Borne de taille de la photo (l'original déposé dans le dossier privé).
SIGNATURE_PHOTO_MAX_BYTES = _int_env("SIGNATURE_PHOTO_MAX_BYTES", 2_000_000)
