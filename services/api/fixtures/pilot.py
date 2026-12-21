"""Provisionnement du **pilote public** (hôtel fictif), séparé des fixtures locales.

`dataset.py` décrit le jeu de **démonstration local** : deux hôtels, une boîte de
capture et des mots de passe de développement assumés — pratique pour la recette,
impropre à une base publique. Le pilote, lui, tourne sur la base réelle avec des
comptes réels :

* les identifiants sont **exigés** (`settings.pilot_env()`) — aucun mot de passe
  de développement n'est réutilisé ;
* un **rejeu ne réécrit aucun mot de passe** déjà en place, ni dans PostgreSQL
  (`upsert_user(preserve_password=True)`) ni dans Stalwart
  (`ensure_account(reset_password=False)`), ni les identifiants chiffrés des
  boîtes déjà provisionnées.

Le **premier compte** créé est la **direction** de l'hôtel : il est admin de son
hôtel (`org_role='admin'`) et **les boîtes sélectionnées à sa création** lui sont
**explicitement rattachées** (`dataset.grant_hotel_admin`). Sans ce rôle,
l'identifiant de direction resterait un membre à zéro droit, zéro boîte et
**aucune** page d'arrivée — un login sans accès à Pierre. Une boîte ajoutée **plus
tard** (commande `fixtures mailboxes`) devient disponible pour attribution depuis
Pierre, mais n'est donnée ni à la direction ni aux membres.

Les **boîtes du pilote** ne sont plus figées : elles se saisissent dans
`PILOT_MAILBOXES` (« `reservation:Réception,direction:Direction` » par défaut),
le domaine de l'hôtel est appliqué aux adresses — **sans `contact@`**.

Il ne crée que l'hôtel fictif, son administrateur, le super-admin Pierre et les
boîtes du site — jamais les données de test (Hôtel B, boîte de capture, corpus).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.services.stalwart_admin import StalwartAdmin

from . import dataset, mailboxes, settings


@dataclass(frozen=True)
class Pilot:
    hotel_name: str
    domain: str
    admin_email: str
    admin_password: str
    org_admin_email: str
    org_admin_password: str
    mailbox_password: str
    mailboxes: tuple[dataset.Mailbox, ...]


def load() -> Pilot:
    """Assemble le jeu du pilote depuis les identifiants fournis par l'environnement."""
    values = settings.pilot_env()
    domain = settings.PILOT_DOMAIN
    return Pilot(
        hotel_name=settings.PILOT_HOTEL_NAME,
        domain=domain,
        admin_email=values["PILOT_ADMIN_EMAIL"],
        admin_password=values["PILOT_ADMIN_PASSWORD"],
        org_admin_email=values["PILOT_CLIENT_EMAIL"],
        org_admin_password=values["PILOT_CLIENT_PASSWORD"],
        mailbox_password=values["PILOT_MAILBOX_PASSWORD"],
        # Liste **configurable** (`PILOT_MAILBOXES`) : le domaine de l'hôtel est
        # appliqué aux adresses, la première boîte est celle par défaut. Par défaut
        # la recette démarre sur `reservation@` et `direction@` — sans `contact@`.
        mailboxes=dataset.parse_mailboxes(settings.PILOT_MAILBOXES, domain),
    )


async def provision(conn, admin: StalwartAdmin, *, log=print) -> None:
    """Rend le pilote disponible ; idempotent et non destructif sur un rejeu."""
    pilot = load()
    token = settings.cipher().encrypt(pilot.mailbox_password.encode("utf-8")).decode("ascii")
    try:
        with conn.cursor() as cur:
            admin_id = dataset.upsert_user(
                cur, None, pilot.admin_email, pilot.admin_password,
                "Administrateur Pierre", "admin", preserve_password=True,
            )
            log(f"👤 Super-admin Pierre prêt (id={admin_id}) : {pilot.admin_email}")

            org_id = dataset.upsert_org(cur, pilot.hotel_name, pilot.domain, "heberge")
            org_admin_id = dataset.upsert_user(
                cur, org_id, pilot.org_admin_email, pilot.org_admin_password,
                f"Direction {pilot.hotel_name}", "client", preserve_password=True,
            )
            log(f"🏨 {pilot.hotel_name} prêt (id={org_id}) : {pilot.domain}")

            # Le pilote est provisionné **après** les migrations : la clé de collecte
            # que la migration 002 n'a pas pu amorcer (l'hôtel n'existait pas encore)
            # est rattachée ici — même règle de dérivation, donc même clé que celle
            # injectée dans la balise de mesure du site.
            key = dataset.ensure_site(cur, org_id, pilot.domain)
            log(f"🌐 Site de collecte rattaché : {key}")
            if key != dataset.site_key(pilot.domain):
                log(
                    "   ⚠️  Clé suffixée (collision de slug) : reporter la valeur "
                    "réelle dans PIERRE_SITE_KEY."
                )

            mailbox_ids = await mailboxes.ensure_hotel_mailboxes(
                cur,
                admin,
                org_id=org_id,
                domain=pilot.domain,
                mailboxes=pilot.mailboxes,
                password=pilot.mailbox_password,
                token=token,
                log=log,
            )

            # Le **premier compte du pilote** est la **direction** : admin de
            # l'hôtel, avec **les boîtes sélectionnées à sa création** rattachées
            # explicitement. Sans cela, le compte reste un membre à zéro droit et
            # zéro boîte — un identifiant sans Dashboard, sans « Gérer mon hôtel »
            # et sans page d'arrivée. Un **rejeu** ne réattribue **rien** : une
            # boîte retirée depuis Pierre reste retirée (le marqueur
            # `access_migrated_at` signe un compte déjà provisionné). Une boîte
            # ajoutée **plus tard** (commande `fixtures mailboxes`) devient
            # disponible pour attribution depuis Pierre, mais n'est **pas**
            # donnée à la direction ni aux membres.
            if dataset.is_hotel_admin(cur, org_admin_id):
                log(
                    f"🔑 Direction déjà admin d'hôtel (id={org_admin_id}) — "
                    "droits et boîtes existants préservés (rejeu)"
                )
            else:
                dataset.grant_hotel_admin(cur, org_admin_id, mailbox_ids)
                log(
                    f"🔑 Direction admin d'hôtel (id={org_admin_id}) : "
                    f"{len(mailbox_ids)} boîte(s) rattachée(s) — Dashboard, "
                    "« Gérer mon hôtel » et messagerie ouverts"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # Relais **sortant** de l'application : Stalwart n'ouvre par défaut que 465
    # (TLS implicite) ; l'envoi réel d'invitations passe par la soumission
    # `stalwart:587` (STARTTLS). On garantit cet écouteur (idempotent) — sa prise
    # en compte exige un redémarrage de Stalwart (les écouteurs sont liés au
    # démarrage) :
    if await admin.ensure_submission_listener():
        log(
            "📮 Écouteur de soumission (587, STARTTLS) créé — "
            "redémarrer Stalwart (`docker compose restart stalwart`) pour l'ouvrir"
        )
    else:
        log("📮 Écouteur de soumission (587, STARTTLS) déjà en place")

    # Trajet **Stalwart → boîte externe** : un relais SMTP authentifié vers le
    # prestataire. Renseigné, il est garanti (idempotent) — le mot de passe n'est
    # **jamais** transmis ici, Stalwart le lit dans **sa** variable d'environnement.
    if settings.RELAY_HOST:
        created = await admin.ensure_outbound_relay(
            host=settings.RELAY_HOST,
            port=settings.RELAY_PORT,
            username=settings.RELAY_USER,
            password_variable=settings.RELAY_PASSWORD_VAR,
            name=settings.RELAY_NAME,
            implicit_tls=settings.RELAY_IMPLICIT_TLS,
        )
        log(
            f"🔀 Relais sortant {'créé' if created else 'mis à jour'} : "
            f"{settings.RELAY_HOST}:{settings.RELAY_PORT} (route « {settings.RELAY_NAME} »)"
        )
    log("✅ Pilote prêt — rejeu idempotent, mots de passe existants préservés")


__all__ = ["Pilot", "load", "provision"]
