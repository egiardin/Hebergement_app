"""Configuration de l'API, lue depuis l'environnement (aucune valeur secrète en dur)."""
import os


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _drive_credentials() -> str:
    """JSON du compte de service Drive : secret **monté** ou valeur inline.

    Le secret d'exécution peut être fourni soit en clair
    (`SIGNATURE_PHOTO_DRIVE_CREDENTIALS`), soit — préféré en conteneur — monté
    comme **fichier** (`SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE`, ex. secret
    Docker monté en lecture seule) : la clé privée n'apparaît alors jamais dans
    l'environnement du processus. Le fichier l'emporte s'il est lisible ; en son
    absence, la fonctionnalité reste **inactive** (aucun réglage exposé).
    """
    path = (os.environ.get("SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE") or "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read()
        except OSError:
            return ""
    return os.environ.get("SIGNATURE_PHOTO_DRIVE_CREDENTIALS", "")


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

# --- Gestion des boîtes mail (lot « organization-mailboxes ») ----------------
# Clé Fernet qui chiffre les identifiants des boîtes (`credentials_encrypted`).
# `None` (absente) ⇒ la création/activation d'une boîte est refusée en **503**.
MAIL_CREDENTIALS_KEY = os.environ.get("MAIL_CREDENTIALS_KEY")
# Session JMAP du compte d'**administration** Stalwart (provisionnement des
# boîtes). L'API a déjà `JMAP_SESSION_URL` (ou `STALWART_JMAP_URL`) vers le même
# serveur ; `STALWART_ADMIN_URL` la surcharge en préprod.
STALWART_ADMIN_URL = (
    os.environ.get("STALWART_ADMIN_URL")
    or os.environ.get("JMAP_SESSION_URL")
    or os.environ.get("STALWART_JMAP_URL")
    or "http://localhost:8090/jmap/session"
)
# Compte administrateur Stalwart au format « utilisateur:motdepasse ». Défaut de
# **développement uniquement**, aligné sur `docker-compose.yml` et les fixtures ;
# en production, la variable d'environnement doit fournir un compte dédié.
STALWART_RECOVERY_ADMIN = os.environ.get(
    "STALWART_RECOVERY_ADMIN", "recovery:RecoveryDev123!"
)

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

# Photo de signature (Google Drive partagé privé de Pierre) — **ouverte à toutes
# les organisations** (équipe Pierre **et** hôtels). Les originaux sont rangés
# dans un **dossier par organisation**, créé sous un **dossier racine privé** du
# Drive partagé. Le navigateur **envoie le fichier** ; l'API seule résout le
# dossier depuis la session et la boîte autorisée (aucun identifiant Drive côté
# client). L'identité de service (compte de service) est un **secret d'exécution**
# ; sans elle, la fonctionnalité est **absente** (réglage non exposé). Aucune
# valeur en dur : tout vient de l'environnement.
SIGNATURE_PHOTO_DRIVE_FOLDER_ID = os.environ.get("SIGNATURE_PHOTO_DRIVE_FOLDER_ID", "")
SIGNATURE_PHOTO_DRIVE_CREDENTIALS = _drive_credentials()
# Borne de taille de l'original accepté (vérifiée sur les **octets réels**).
SIGNATURE_PHOTO_MAX_BYTES = _int_env("SIGNATURE_PHOTO_MAX_BYTES", 2_000_000)
