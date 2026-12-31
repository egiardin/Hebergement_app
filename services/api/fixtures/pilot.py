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

`attach_super_admin` (commande `fixtures admin`) complète ce provisionnement : il
**rattache le login déployé** du super-admin à l'**organisation Pierre** et à
**sa** boîte explicite. Cette étape est **volontairement séparée** (jamais un
effet de bord de `pilot`) : on ne rattache un compte que sur demande explicite,
et un rejeu ne réécrit ni mot de passe, ni rôle, ni boîte.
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
    # Config du relais sortant **validée avant toute écriture** : un relais
    # configuré sans identifiants arrête l'opérateur maintenant, jamais après avoir
    # déclaré la route utilisable. Sans relais (`RELAY_HOST` vide), la recette
    # locale tourne inchangée (route MX par défaut intacte).
    relay = settings.relay_env()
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
            # et sans page d'arrivée.
            #
            # Un **rejeu** ne réattribue **rien** : la décision ne repose **que**
            # sur le marqueur d'un compte **déjà provisionné**
            # (`access_migrated_at`), **jamais** sur le rôle courant. Une direction
            # repassée « membre » et amputée d'une boîte depuis Pierre **le reste**
            # après rejeu — sa promotion éventuelle est une action **explicite**
            # dans Admin Pierre. Une boîte ajoutée **plus tard** (commande
            # `fixtures mailboxes`) devient disponible pour attribution depuis
            # Pierre, sans être donnée à la direction ni aux membres.
            if dataset.is_provisioned(cur, org_admin_id):
                log(
                    f"🔑 Direction déjà provisionnée (id={org_admin_id}) — "
                    "rôle et boîtes actuels préservés (rejeu)"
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
    # **jamais** transmis ici : Stalwart lit **sa** variable d'environnement
    # (`relay["password_var"]`, injectée dans le service Stalwart par Compose),
    # dont on ne journalise que la **présence**. Le relais n'est **pas** appliqué à
    # tout le courrier distant : seuls les domaines **activés**
    # (`PREPROD_RELAY_DOMAINS`, distincts d'`INVITE_SENDER_DOMAINS`) et un expéditeur
    # **authentifié** y sont acheminés ; la remise **locale** reste prioritaire et
    # tout autre cas garde la règle sortante précédente (MX direct par défaut). La
    # règle sortante **précédente** est conservée pour une **restauration
    # explicite** (`StalwartAdmin.restore_outbound_route`) : la remise MX directe
    # reste disponible.
    if relay is not None:
        previous: list[dict] = []
        created = await admin.ensure_outbound_relay(
            host=relay["host"],
            port=relay["port"],
            username=relay["user"],
            password_variable=relay["password_var"],
            name=relay["name"],
            implicit_tls=relay["implicit_tls"],
            domains=relay["domains"],
            on_previous=previous.append,
        )
        log(
            f"🔀 Relais sortant {'créé' if created else 'mis à jour'} : "
            f"{relay['host']}:{relay['port']} (route « {relay['name']} », "
            f"secret référencé « {relay['password_var']} » présent, "
            f"domaines activés : {', '.join(relay['domains'])})"
        )
        if previous:
            log(
                "↩️ Règle sortante précédente conservée (restauration : "
                f"StalwartAdmin.restore_outbound_route) : {previous[0]}"
            )
    log("✅ Pilote prêt — rejeu idempotent, mots de passe existants préservés")


async def attach_super_admin(conn, admin: StalwartAdmin, *, log=print) -> dict:
    """Rattache le **login déployé** du super-admin à l'organisation Pierre.

    Entrée de la commande `fixtures admin` — **rejouable** et **jamais
    automatique** : elle ne crée **aucun** compte (le login doit **exister** et
    être un **super-admin**, `role='admin'`), rattache l'organisation Pierre (une
    organisation ordinaire) et **la boîte explicite** de ce login.

    Un **premier rattachement explicite** (le login n'est pas encore dans Pierre) se
    distingue d'un **rejeu** (il y est déjà) : la boîte explicite n'est attribuée
    **qu'au premier**, jamais rétablie ensuite. Un **retrait** fait depuis Pierre
    reste donc acquis. L'identité, le mot de passe et les rôles (global et d'hôtel)
    sont **préservés**, et le rattachement ne déplace **ni** compte **ni** boîte d'un
    client (une organisation ou une boîte étrangère est refusée).

    Erreurs : `SystemExit` si le login déployé est absent, s'il n'est pas un
    super-admin, ou s'il est déjà rattaché à une **autre** organisation.
    """
    values = settings.pierre_env()
    email = values["PIERRE_ADMIN_EMAIL"]
    domain = settings.PIERRE_DOMAIN
    boxes = dataset.parse_mailboxes(values["PIERRE_ADMIN_MAILBOX"], domain)
    password = settings.new_mailbox_password()
    token = settings.cipher().encrypt(password.encode("utf-8")).decode("ascii")
    try:
        with conn.cursor() as cur:
            state = dataset.find_user_state(cur, email)
            if state is None:
                raise SystemExit(
                    f"Login « {email} » introuvable en base : la commande rattache un "
                    "compte **existant** (le super-admin déployé), elle n'en crée aucun."
                )
            user_id, current_org_id, role = state
            if role != "admin":
                raise SystemExit(
                    f"Login « {email} » n'est pas un super-admin (rôle « {role} ») : la "
                    "commande ne rattache qu'un compte d'administration Pierre."
                )
            org_id = dataset.upsert_org(
                cur, settings.PIERRE_ORG_NAME, domain, settings.PIERRE_PLAN
            )
            if current_org_id is not None and current_org_id != org_id:
                raise SystemExit(
                    f"Login « {email} » est déjà rattaché à une autre organisation "
                    f"(id={current_org_id}) : le rattachement ne déplace aucun compte "
                    "d'un client."
                )
            # Un **premier rattachement** : le login n'était pas encore dans Pierre.
            # Un **rejeu** : il y est déjà — la boîte explicite n'est alors **pas**
            # réattribuée (un retrait fait depuis Pierre reste acquis).
            first_attachment = current_org_id != org_id
            dataset.attach_user_to_org(cur, user_id, org_id)
            log(
                f"🏢 Login {email} rattaché à l'organisation "
                f"« {settings.PIERRE_ORG_NAME} » (id={org_id}) : {domain}"
            )
            mailbox_ids = await mailboxes.ensure_hotel_mailboxes(
                cur,
                admin,
                org_id=org_id,
                domain=domain,
                mailboxes=boxes,
                password=password,
                token=token,
                log=log,
            )
            if first_attachment:
                dataset.attach_mailboxes(cur, user_id, mailbox_ids)
                log(
                    f"📬 Boîte(s) rattachée(s) explicitement à {email} : "
                    f"{len(mailbox_ids)} — mot de passe et rôle préservés"
                )
            else:
                log(
                    f"🔒 {email} déjà rattaché à « {settings.PIERRE_ORG_NAME} » — "
                    "boîte(s) actuelle(s) préservée(s) (rejeu)"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"user_id": user_id, "org_id": org_id, "mailbox_ids": mailbox_ids}


__all__ = ["Pilot", "load", "provision", "attach_super_admin"]
