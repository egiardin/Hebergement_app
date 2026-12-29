"""Fixtures partagées des tests de l'API Lot 2.

On injecte un faux dépôt (FakeRepo) via `app.dependency_overrides[get_repo]`,
ce qui permet de tester toute la logique de routage, d'authentification et de
permissions sans base PostgreSQL ni Docker.
"""
import os
import sys
import threading
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app.db import (
    InvitationConflict,
    MailboxConflict,
    OrgArchived,
    OrgConflict,
    QuotaExceeded,
)
from app.deps import get_repo
from app.main import app as fastapi_app
from app.security import hash_password

# --- Jeux de données de référence -----------------------------------------

ORG_HOTEL_A = {
    "id": 1,
    "name": "Hôtel A",
    "domain": "hotel-a.localhost",
    "plan": "heberge",
    "status": "active",
    "archived_at": None,
    "mailbox_quota": None,
}
ORG_RESTO_B = {
    "id": 2,
    "name": "Resto B",
    "domain": "resto-b.localhost",
    "plan": "analyse",
    "status": "active",
    "archived_at": None,
    "mailbox_quota": None,
}

ADMIN_PASSWORD = "admin1234"
CLIENT_PASSWORD = "hotel1234"

SUMMARY_PAYLOAD = {
    "kpi": {
        "geo_score": 90,
        "ai_visits": 42,
        "crawls": 25,
        "live_fetches": 12,
        "human_referrals": 5,
        "blocked_scrapers": 18,
        "errors_404": 1,
        "avg_latency_ms": 6.2,
        "bytes_ai": 154200,
    },
    "by_bot": [{"bot_name": "OpenAI", "hits": 20}],
    "timeline": [{"day": "2026-12-07", "crawls": 5, "live_fetches": 3, "referrals": 1}],
    "top_pages": [
        {
            "domain": "hotel-a.localhost",
            "path": "/",
            "hits": 15,
            "live_hits": 4,
            "human_clicks": 2,
        }
    ],
    "alerts_404": [
        {"domain": "hotel-a.localhost", "path": "/tarifs", "bot_name": "Claude", "hits": 1}
    ],
    "geo_files": {"/llms.txt": 2, "/robots.txt": 4, "/sitemap.xml": 1},
}

ORG_STATS = [
    {
        "id": 1,
        "name": "Hôtel A",
        "domain": "hotel-a.localhost",
        "plan": "heberge",
        "mailbox_count": 3,
        "hits_7d": 30,
    },
    {
        "id": 2,
        "name": "Resto B",
        "domain": "resto-b.localhost",
        "plan": "analyse",
        "mailbox_count": 0,
        "hits_7d": 4,
    },
]


class FakeRepo:
    """Implémentation en mémoire de l'interface PgRepo pour les tests."""

    def __init__(self):
        # Copies : les mutations (renommage, archivage) ne doivent **jamais**
        # contaminer les constantes de module partagées entre tests.
        self.orgs = {
            ORG_HOTEL_A["id"]: dict(ORG_HOTEL_A),
            ORG_RESTO_B["id"]: dict(ORG_RESTO_B),
        }
        self.users_by_email = {}
        self.users_by_id = {}
        self.documents = []
        self.document_files = {}
        self.summary = SUMMARY_PAYLOAD
        self.daily_rows = []
        self.org_stats = ORG_STATS
        # Droits d'accès par boîte (Lot 8) : boîtes de chaque organisation et
        # rattachements `user_id -> {mailbox_id}` (vide = propriétaire).
        self.org_mailboxes = {
            1: [
                _mailbox_row(1, 1, "contact@hotel-a.localhost", "Réception"),
                _mailbox_row(2, 1, "reservations@hotel-a.localhost", "Réservations"),
                _mailbox_row(3, 1, "direction@hotel-a.localhost", "Direction"),
            ],
            2: [],
        }
        self.grants: dict[int, set[int]] = {}
        # Verrous par boîte (miroir du verrou consultatif PostgreSQL) : sérialise
        # les mutations d'une même boîte entre appels concurrents.
        self._mailbox_locks: dict[int, threading.Lock] = {}
        # Droits explicites par membre (`user_permissions`) : un membre n'a que
        # ceux-ci (l'admin d'hôtel, lui, les dérive de son rôle).
        self.user_permissions: dict[int, set[str]] = {}
        # Journal des modifications d'accès (qui, quoi, pour quel hôtel).
        self.access_events: list[dict] = []
        # Invitations et boîte de capture des envois (canal `outbox`).
        self.invitations: dict[int, dict] = {}
        self.outbox: list[dict] = []
        self.outbox_failure = False
        self._next_invitation_id = 1
        # --- Dashboard hôtelier V1 -----------------------------------------
        # Un site rattaché à chaque organisation (clé publique -> domaine).
        self.sites = {
            "site-1": {"id": 1, "org_id": 1, "domain": ORG_HOTEL_A["domain"]},
            "site-2": {"id": 2, "org_id": 2, "domain": ORG_RESTO_B["domain"]},
        }
        self.site_events: list[dict] = []
        self.bot_rows: list[dict] = []

    # --- Injection de données ---------------------------------------------
    def add_user(self, user):
        self.users_by_email[user["email"]] = user
        self.users_by_id[user["id"]] = user
        return user

    # --- Interface PgRepo --------------------------------------------------
    def get_user_by_email(self, email):
        return self.users_by_email.get(email)

    def get_user_by_id(self, user_id):
        return self.users_by_id.get(user_id)

    def list_org_users(self, org_id):
        users = [
            {
                "id": user["id"],
                "email": user["email"],
                "full_name": user["full_name"],
                "role": user["role"],
                "org_role": user.get("org_role", "member"),
                "status": user.get("status", "active"),
                "mailbox_ids": sorted(self.grants.get(user["id"], set())),
                "permissions": sorted(self.user_permissions.get(user["id"], set())),
            }
            for user in self.users_by_id.values()
            if user.get("org_id") == org_id
        ]
        return sorted(users, key=lambda item: item["id"])

    def list_user_permissions(self, user_id):
        return sorted(self.user_permissions.get(user_id, set()))

    def set_user_permissions(self, user_id, permissions):
        self.user_permissions[user_id] = set(permissions)

    def list_org_mailboxes(self, org_id):
        return [dict(mailbox) for mailbox in self.org_mailboxes.get(org_id, [])]

    def create_user(self, org_id, email, password_hash, full_name, role):
        user_id = max(self.users_by_id, default=0) + 1
        self.add_user(
            {
                "id": user_id,
                "email": email,
                "password_hash": password_hash,
                "full_name": full_name,
                "role": role,
                "org_id": org_id,
            }
        )
        return {"id": user_id, "email": email, "full_name": full_name, "role": role}

    def set_user_mailboxes(self, user_id, mailbox_ids):
        self.grants[user_id] = set(mailbox_ids)

    # --- Boîtes mail : gestion (migration 006) ----------------------------
    def _find_mailbox(self, mailbox_id):
        """Ligne **mutable** d'une boîte (tous organisations confondues), ou `None`."""
        for mailboxes in self.org_mailboxes.values():
            for mailbox in mailboxes:
                if mailbox["id"] == mailbox_id:
                    return mailbox
        return None

    def count_org_mailboxes(self, org_id):
        """Usage = nombre de lignes `mailboxes`, **tous états confondus**."""
        return len(self.org_mailboxes.get(org_id, []))

    def get_mailbox(self, mailbox_id):
        mailbox = self._find_mailbox(mailbox_id)
        return dict(mailbox) if mailbox else None

    def get_mailbox_by_address(self, address):
        for mailboxes in self.org_mailboxes.values():
            for mailbox in mailboxes:
                if mailbox["address"] == address:
                    return dict(mailbox)
        return None

    def reserve_mailbox(
        self,
        org_id,
        address,
        display_name,
        *,
        capacity,
        op_token,
        credentials_encrypted,
        actor_user_id=None,
    ):
        org = self.orgs.get(org_id)
        if org is None:
            raise KeyError(org_id)
        if (org.get("status") or "active") == "archived":
            raise OrgArchived(org_id)
        if self.get_mailbox_by_address(address) is not None:
            raise MailboxConflict(address)
        used = self.count_org_mailboxes(org_id)
        quota = org.get("mailbox_quota")
        if capacity != "platform":
            if quota is None:
                raise QuotaExceeded("self_service_closed", quota, used)
            if used >= int(quota):
                raise QuotaExceeded("quota_reached", quota, used)
        mailbox_id = (
            max(
                (mailbox["id"] for boxes in self.org_mailboxes.values() for mailbox in boxes),
                default=0,
            )
            + 1
        )
        self.org_mailboxes.setdefault(org_id, []).append(
            {
                "id": mailbox_id,
                "org_id": org_id,
                "address": address,
                "display_name": display_name,
                "state": "provisioning",
                "created_at": datetime.now(timezone.utc),
                "provisioned_at": None,
                "suspended_at": None,
                "last_error": None,
                "stalwart_account_id": None,
                "op_token": op_token,
                "permissions_before_suspend": None,
                "credentials_encrypted": credentials_encrypted,
            }
        )
        self.log_access_event(
            org_id, actor_user_id, "mailbox_reserved", None, {"address": address}
        )
        return mailbox_id

    def claim_mailbox_operation(
        self, mailbox_id, *, op_token, expected_token=None, credentials_encrypted=None
    ):
        """Pose un jeton neuf (**compare-and-set strict**) et renvoie la ligne.

        Comme `PgRepo.claim_mailbox_operation` : si `expected_token` est fourni, le
        jeton courant doit **encore** valoir cette valeur, sinon `None` (un seul
        appelant concurrent réussit). Renvoie `None` si la boîte est absente.
        """
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None:
            return None
        if expected_token is not None and mailbox.get("op_token") != expected_token:
            return None
        mailbox["op_token"] = op_token
        if credentials_encrypted is not None:
            mailbox["credentials_encrypted"] = credentials_encrypted
        return dict(mailbox)

    def try_mailbox_guard(self, mailbox_id):
        """**Tente** d'acquérir le verrou par boîte (miroir de `pg_try_advisory_lock`).

        Miroir en mémoire du verrou consultatif `PgRepo.try_mailbox_guard` : un
        `threading.Lock` **par boîte**, pris **sans attendre** (`blocking=False`).
        L'appelant qui échoue **rend la main** et réessaie — jamais de blocage de la
        boucle d'événements, donc deux requêtes d'un worker **mono-processus** ne
        s'interbloquent pas. Les mutations de boîtes **différentes** restent
        indépendantes.
        """
        lock = self._mailbox_locks.setdefault(int(mailbox_id), threading.Lock())
        return lock.acquire(blocking=False)

    def release_mailbox_guard(self, mailbox_id):
        """Relâche le verrou par boîte (miroir de `pg_advisory_unlock`)."""
        lock = self._mailbox_locks.get(int(mailbox_id))
        if lock is not None and lock.locked():
            lock.release()

    def list_mailboxes_missing_account(self, org_id=None):
        """Boîtes **sans preuve de rattachement** (`stalwart_account_id` vide)."""
        rows = []
        for box_org_id, mailboxes in self.org_mailboxes.items():
            if org_id is not None and box_org_id != org_id:
                continue
            for mailbox in mailboxes:
                if mailbox.get("stalwart_account_id") is None:
                    rows.append(dict(mailbox))
        return sorted(rows, key=lambda item: item["id"])

    def set_mailbox_account_id(self, mailbox_id, stalwart_account_id):
        """Enregistre la preuve de rattachement **si elle manque** (rejouable)."""
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None or mailbox.get("stalwart_account_id") is not None:
            return None
        mailbox["stalwart_account_id"] = stalwart_account_id
        return dict(mailbox)

    def set_mailbox_provisioned(
        self, mailbox_id, *, credentials_encrypted, op_token, stalwart_account_id=None
    ):
        mailbox = self._find_mailbox(mailbox_id)
        if (
            mailbox is None
            or mailbox.get("op_token") != op_token
            or mailbox.get("state") not in ("provisioning", "failed")
        ):
            return None
        mailbox.update(
            {
                "state": "active",
                "credentials_encrypted": credentials_encrypted,
                "stalwart_account_id": stalwart_account_id or mailbox.get("stalwart_account_id"),
                "provisioned_at": datetime.now(timezone.utc),
                "suspended_at": None,
                "last_error": None,
            }
        )
        return dict(mailbox)

    def set_mailbox_state(self, mailbox_id, state, *, op_token, last_error=None):
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None or mailbox.get("op_token") != op_token:
            return None
        mailbox["state"] = state
        if state == "suspended":
            mailbox["suspended_at"] = mailbox.get("suspended_at") or datetime.now(timezone.utc)
        elif state == "active":
            mailbox["suspended_at"] = None
        mailbox["last_error"] = last_error
        return dict(mailbox)

    def set_mailbox_permission_reference(self, mailbox_id, reference, *, op_token):
        """Écrit (ou **efface**) l'état de référence des permissions (migration 008).

        Miroir de `PgRepo.set_mailbox_permission_reference` : `reference` `None`
        efface la colonne (réactivation). **Conditionné au jeton d'opération**.
        """
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None or mailbox.get("op_token") != op_token:
            return None
        mailbox["permissions_before_suspend"] = reference
        return dict(mailbox)

    def set_mailbox_credentials(
        self, mailbox_id, *, credentials_encrypted, op_token, stalwart_account_id=None
    ):
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None or mailbox.get("op_token") != op_token:
            return None
        mailbox["credentials_encrypted"] = credentials_encrypted
        if stalwart_account_id is not None:
            mailbox["stalwart_account_id"] = stalwart_account_id
        return dict(mailbox)

    def finalize_mailbox_reactivation(
        self, mailbox_id, *, credentials_encrypted, op_token, stalwart_account_id=None
    ):
        """**Finalise** une réactivation en **une** mise à jour (miroir de `PgRepo`).

        Comme `PgRepo.finalize_mailbox_reactivation` : identifiants réécrits,
        référence des permissions **effacée** et passage à `active` — **tout ou
        rien**, conditionné au jeton d'opération. Renvoie `None` si le jeton ne
        correspond plus (retour tardif neutralisé).
        """
        mailbox = self._find_mailbox(mailbox_id)
        if mailbox is None or mailbox.get("op_token") != op_token:
            return None
        mailbox["credentials_encrypted"] = credentials_encrypted
        if stalwart_account_id is not None:
            mailbox["stalwart_account_id"] = stalwart_account_id
        mailbox["permissions_before_suspend"] = None
        mailbox["state"] = "active"
        mailbox["suspended_at"] = None
        mailbox["last_error"] = None
        return dict(mailbox)

    def delete_mailbox(self, mailbox_id, *, op_token, actor_user_id=None):
        for org_id, mailboxes in self.org_mailboxes.items():
            for mailbox in list(mailboxes):
                if mailbox["id"] == mailbox_id and mailbox.get("op_token") == op_token:
                    mailboxes.remove(mailbox)
                    self.log_access_event(
                        org_id, actor_user_id, "mailbox_deleted", None,
                        {"address": mailbox["address"]},
                    )
                    return {
                        "id": mailbox_id,
                        "org_id": org_id,
                        "address": mailbox["address"],
                        "display_name": mailbox.get("display_name", ""),
                    }
        return None

    def set_org_mailbox_quota(self, org_id, quota, *, actor_user_id=None):
        org = self.orgs.get(org_id)
        if org is None:
            raise KeyError(org_id)
        org["mailbox_quota"] = quota
        self.log_access_event(
            org_id, actor_user_id, "mailbox_quota_updated", None, {"quota": quota}
        )
        return dict(org)

    # --- Comptes, rôles et invitations d'hôtel (migration 003) -------------
    def create_user_with_access(
        self,
        org_id,
        email,
        password_hash,
        full_name,
        role,
        permissions,
        mailbox_ids,
        org_role="member",
        actor_user_id=None,
        access_expires_at=None,
    ):
        user_id = max(self.users_by_id, default=0) + 1
        user = {
            "id": user_id,
            "email": email,
            "password_hash": password_hash,
            "full_name": full_name,
            "role": role,
            "org_id": org_id,
            "org_role": org_role,
            "status": "active",
            "session_epoch": 1,
            "access_expires_at": access_expires_at,
        }
        self.add_user(user)
        self.grants[user_id] = set(mailbox_ids)
        self.user_permissions[user_id] = set(permissions or [])
        return {
            "id": user_id,
            "email": email,
            "full_name": full_name,
            "role": role,
            "org_role": org_role,
            "permissions": list(permissions or []),
            "mailbox_ids": list(mailbox_ids),
            "access_expires_at": access_expires_at,
        }

    def set_user_access(
        self, user_id, permissions, mailbox_ids, actor_user_id=None, action="access_updated"
    ):
        self.grants[user_id] = set(mailbox_ids)
        self.user_permissions[user_id] = set(permissions or [])
        # Journalisation (comme `PgRepo.set_user_access`) : qui, quoi, pour quel hôtel.
        org_id = (self.users_by_id.get(user_id) or {}).get("org_id")
        self.log_access_event(org_id, actor_user_id, action, target_user_id=user_id)
        return {
            "id": user_id,
            "permissions": list(permissions or []),
            "mailbox_ids": list(mailbox_ids),
        }

    def set_org_role(self, user_id, org_role, actor_user_id=None):
        user = self.users_by_id[user_id]
        user["org_role"] = org_role
        return {
            "id": user_id,
            "email": user["email"],
            "org_id": user.get("org_id"),
            "org_role": org_role,
            "status": user.get("status", "active"),
        }

    def set_user_status(self, user_id, status, actor_user_id=None):
        user = self.users_by_id[user_id]
        user["status"] = status
        # Comme `PgRepo.set_user_status` : une désactivation **révoque les sessions
        # ouvertes** en incrémentant `session_epoch` (les jetons déjà émis caduc).
        if status == "disabled":
            user["session_epoch"] = int(user.get("session_epoch") or 1) + 1
        return {
            "id": user_id,
            "email": user["email"],
            "org_id": user.get("org_id"),
            "status": status,
            "org_role": user.get("org_role", "member"),
            "session_epoch": user.get("session_epoch", 1),
        }

    def bump_session_epoch(self, user_id):
        user = self.users_by_id[user_id]
        user["session_epoch"] = int(user.get("session_epoch") or 1) + 1
        return user["session_epoch"]

    def count_org_admins(self, org_id):
        return sum(
            1
            for user in self.users_by_id.values()
            if user.get("org_id") == org_id
            and user.get("role") == "client"
            and user.get("org_role") == "admin"
            and user.get("status", "active") == "active"
        )

    def log_access_event(
        self, org_id, actor_user_id, action, target_user_id=None, details=None
    ):
        self.access_events.append(
            {
                "org_id": org_id,
                "actor_user_id": actor_user_id,
                "action": action,
                "target_user_id": target_user_id,
                "details": dict(details or {}),
            }
        )

    def list_access_events(self, org_id, limit=50):
        return [event for event in self.access_events if event["org_id"] == org_id][-limit:]

    # --- Invitations & boîte de capture (migration 003) -------------------
    def create_invitation(
        self,
        org_id,
        email,
        token_hash,
        permissions,
        mailbox_ids,
        expires_at,
        invited_by=None,
        full_name="",
        org_role="member",
        kind="external",
        login=None,
        delivery_email=None,
        duration_days=0,
        duration_months=0,
        mailbox_local_part=None,
        created_mailbox_id=None,
    ):
        now = datetime.now(timezone.utc)
        for existing in self.invitations.values():
            if existing["org_id"] != org_id or existing["email"] != email:
                continue
            if existing["consumed_at"] is not None or existing["revoked_at"] is not None:
                continue
            if existing["expires_at"] <= now:
                # Invitation expirée encore en attente : on la ferme (comme la
                # migration/`PgRepo.create_invitation`) pour libérer l'adresse.
                existing["revoked_at"] = now
                continue
            # Invitation réellement en attente : l'index unique partiel bloque.
            raise InvitationConflict()
        invitation_id = self._next_invitation_id
        self._next_invitation_id += 1
        invitation = {
            "id": invitation_id,
            "org_id": org_id,
            "email": email,
            "full_name": full_name,
            "token_hash": token_hash,
            "permissions": list(permissions),
            "mailbox_ids": list(mailbox_ids),
            "expires_at": expires_at,
            "consumed_at": None,
            "revoked_at": None,
            "delivery_status": "pending",
            "delivery_error": None,
            "invited_by": invited_by,
            "org_role": org_role,
            "kind": kind,
            "login": login,
            "delivery_email": delivery_email,
            "duration_days": duration_days,
            "duration_months": duration_months,
            "mailbox_local_part": mailbox_local_part,
            "created_mailbox_id": created_mailbox_id,
        }
        self.invitations[invitation_id] = invitation
        self.log_access_event(org_id, invited_by, "invitation_created", None, {"email": email})
        return dict(invitation)

    def has_pending_invitation_email(self, org_id, email):
        """Une invitation **réellement en attente** occupe déjà (hôtel, adresse)."""
        now = datetime.now(timezone.utc)
        for invitation in self.invitations.values():
            if (
                invitation["org_id"] == org_id
                and invitation["email"] == email
                and invitation["consumed_at"] is None
                and invitation["revoked_at"] is None
                and invitation["expires_at"] > now
            ):
                return True
        return False

    def _invitation_public(self, invitation):
        actor = self.users_by_id.get(invitation.get("invited_by") or 0)
        return {
            "id": invitation["id"],
            "email": invitation["email"],
            "full_name": invitation["full_name"],
            "permissions": list(invitation["permissions"]),
            "mailbox_ids": list(invitation["mailbox_ids"]),
            "expires_at": invitation["expires_at"],
            "consumed_at": invitation["consumed_at"],
            "revoked_at": invitation["revoked_at"],
            "created_at": invitation.get("created_at"),
            "delivery_status": invitation["delivery_status"],
            "delivery_error": invitation["delivery_error"],
            "org_role": invitation.get("org_role", "member"),
            "kind": invitation.get("kind", "external"),
            "login": invitation.get("login"),
            "delivery_email": invitation.get("delivery_email"),
            "duration_days": invitation.get("duration_days", 0),
            "duration_months": invitation.get("duration_months", 0),
            "invited_by_email": actor["email"] if actor else None,
        }

    def list_org_invitations(self, org_id):
        return [
            self._invitation_public(invitation)
            for invitation in self.invitations.values()
            if invitation["org_id"] == org_id
        ][::-1]

    def get_invitation_by_token_hash(self, token_hash):
        for invitation in self.invitations.values():
            if invitation["token_hash"] == token_hash:
                return dict(invitation)
        return None

    def get_invitation(self, invitation_id, org_id):
        invitation = self.invitations.get(invitation_id)
        if invitation is None or invitation["org_id"] != org_id:
            return None
        return {
            **{k: invitation[k] for k in (
                "id", "org_id", "email", "full_name", "permissions", "mailbox_ids",
                "expires_at", "consumed_at", "revoked_at", "delivery_status", "delivery_error",
            )},
            "org_role": invitation.get("org_role", "member"),
            "kind": invitation.get("kind", "external"),
            "login": invitation.get("login"),
            "delivery_email": invitation.get("delivery_email"),
            "duration_days": invitation.get("duration_days", 0),
            "duration_months": invitation.get("duration_months", 0),
        }

    def revoke_invitation(self, invitation_id, org_id, actor_user_id=None):
        invitation = self.invitations.get(invitation_id)
        if (
            invitation is None
            or invitation["org_id"] != org_id
            or invitation["consumed_at"] is not None
            or invitation["revoked_at"] is not None
        ):
            return False
        invitation["revoked_at"] = datetime.now(timezone.utc)
        self.log_access_event(
            org_id, actor_user_id, "invitation_revoked", None, {"invitation_id": invitation_id}
        )
        return True

    def rotate_invitation_token(self, invitation_id, token_hash, expires_at):
        invitation = self.invitations[invitation_id]
        invitation["token_hash"] = token_hash
        invitation["expires_at"] = expires_at
        invitation["delivery_status"] = "pending"
        invitation["delivery_error"] = None

    def mark_invitation_delivery(self, invitation_id, status, error=None):
        invitation = self.invitations[invitation_id]
        invitation["delivery_status"] = status
        invitation["delivery_error"] = error

    def accept_invitation(
        self, token_hash, email, password_hash, full_name, mailbox_ids, access_expires_at=None
    ):
        invitation = None
        for candidate in self.invitations.values():
            if candidate["token_hash"] == token_hash:
                invitation = candidate
                break
        # Jeton inexistant, déjà consommé, révoqué ou expiré : aucun compte créé.
        if (
            invitation is None
            or invitation["consumed_at"] is not None
            or invitation["revoked_at"] is not None
            or invitation["expires_at"] <= datetime.now(timezone.utc)
        ):
            return None
        if email in self.users_by_email:
            # Équivalent d'une violation d'unicité (adresse déjà rattachée à un compte).
            raise psycopg2.errors.UniqueViolation(email)
        invitation["consumed_at"] = datetime.now(timezone.utc)
        allowed = [
            mailbox_id
            for mailbox_id in mailbox_ids
            if any(
                mailbox["id"] == mailbox_id
                for mailbox in self.org_mailboxes.get(invitation["org_id"], [])
            )
        ]
        org_role = invitation.get("org_role") or "member"
        created = self.create_user_with_access(
            org_id=invitation["org_id"],
            email=email,
            password_hash=password_hash,
            full_name=full_name or invitation["full_name"] or email,
            role="client",
            # Un administrateur d'hôtel tire ses droits de son rôle : aucune
            # permission stockée (même invariant que `PgRepo.accept_invitation`).
            permissions=[] if org_role == "admin" else list(invitation["permissions"]),
            mailbox_ids=allowed,
            org_role=org_role,
            access_expires_at=access_expires_at,
        )
        created["org_id"] = invitation["org_id"]
        return created

    # --- Canal d'envoi (boîte de capture) ---------------------------------
    def insert_outbox_message(self, to_address, subject, body):
        if self.outbox_failure:
            raise RuntimeError("outbox indisponible")
        message = {
            "id": len(self.outbox) + 1,
            "to_address": to_address,
            "subject": subject,
            "body": body,
            "created_at": datetime.now(timezone.utc),
            "error": None,
        }
        self.outbox.append(message)
        return dict(message)

    def list_outbox_messages(self, limit=20):
        return [dict(message) for message in self.outbox[-limit:]]

    def get_org(self, org_id):
        return self.orgs.get(org_id)

    def org_domain_dependencies(self, org_id, domain):
        return {
            "sites": sum(1 for s in self.sites.values() if s["org_id"] == org_id),
            "mailboxes": len(self.org_mailboxes.get(org_id, [])),
            "measurements": sum(
                1 for e in self.site_events if e["domain"] == domain
            ) + sum(1 for r in self.bot_rows if r.get("domain") == domain),
        }

    def list_orgs_with_stats(self, days=7):
        stats = {row["id"]: row for row in self.org_stats}
        rows = []
        for org in sorted(self.orgs.values(), key=lambda item: item["id"]):
            extra = stats.get(org["id"], {})
            rows.append(
                {
                    "id": org["id"],
                    "name": org["name"],
                    "domain": org["domain"],
                    "plan": org["plan"],
                    "status": org.get("status", "active"),
                    "archived_at": org.get("archived_at"),
                    "mailbox_count": extra.get(
                        "mailbox_count", len(self.org_mailboxes.get(org["id"], []))
                    ),
                    "hits_7d": extra.get("hits_7d", 0),
                }
            )
        return rows

    # --- Organisations (console Administration Pierre) --------------------
    def create_org(self, name, domain, plan, actor_user_id=None):
        if any(org["domain"] == domain for org in self.orgs.values()):
            raise OrgConflict(domain)
        org_id = max(self.orgs, default=0) + 1
        org = {
            "id": org_id,
            "name": name,
            "domain": domain,
            "plan": plan,
            "status": "active",
            "archived_at": None,
        }
        self.orgs[org_id] = org
        self.log_access_event(
            org_id, actor_user_id, "organization_created", None,
            {"domain": domain, "plan": plan},
        )
        return dict(org)

    def update_org(self, org_id, name, domain, plan, actor_user_id=None):
        if any(
            org["id"] != org_id and org["domain"] == domain
            for org in self.orgs.values()
        ):
            raise OrgConflict(domain)
        org = self.orgs.get(org_id)
        if org is None:
            raise KeyError(org_id)
        org.update({"name": name, "domain": domain, "plan": plan})
        self.log_access_event(
            org_id, actor_user_id, "organization_updated", None,
            {"domain": domain, "plan": plan},
        )
        return dict(org)

    def set_org_status(self, org_id, status, actor_user_id=None):
        org = self.orgs.get(org_id)
        if org is None:
            raise KeyError(org_id)
        org["status"] = status
        org["archived_at"] = datetime.now(timezone.utc) if status == "archived" else None
        self.log_access_event(
            org_id,
            actor_user_id,
            "organization_archived" if status == "archived" else "organization_reactivated",
        )
        return dict(org)

    def analytics_summary(self, domain, days):
        data = dict(self.summary)
        data["domain"] = domain
        data["days"] = days
        return data

    def analytics_daily_rows(self, domain, days):
        return self.daily_rows

    def list_documents(self, org_id, doc_type):
        docs = self.documents
        if org_id is not None:
            docs = [d for d in docs if d["org_id"] == org_id]
        if doc_type is not None:
            docs = [d for d in docs if d["doc_type"] == doc_type]
        return [_public_document(d) for d in docs]

    def get_document(self, doc_id):
        for doc in self.documents:
            if doc["id"] == doc_id:
                return dict(doc)
        return None

    # --- Dashboard hôtelier V1 --------------------------------------------
    def get_org_by_domain(self, domain):
        for org in self.orgs.values():
            if org["domain"] == domain:
                return dict(org)
        return None

    def get_site_by_key(self, site_key):
        site = self.sites.get(site_key)
        return dict(site) if site else None

    def insert_site_events(self, rows):
        inserted = 0
        for row in rows:
            (domain, session_id, event_type, action, path, referer,
             utm_source, utm_medium, utm_campaign, event_key, occurred_at) = row
            if any(
                event["domain"] == domain and event["event_key"] == event_key
                for event in self.site_events
            ):
                continue  # réémission ignorée (même clé d'idempotence)
            self.site_events.append(
                {
                    "id": len(self.site_events) + 1,
                    "domain": domain,
                    "session_id": session_id,
                    "event_type": event_type,
                    "action": action,
                    "path": path,
                    "referer": referer,
                    "utm_source": utm_source,
                    "utm_medium": utm_medium,
                    "utm_campaign": utm_campaign,
                    "event_key": event_key,
                    "ts": occurred_at,
                }
            )
            inserted += 1
        return inserted

    def site_events_first_ts(self, domain):
        stamps = [event["ts"] for event in self.site_events if event["domain"] == domain]
        return min(stamps) if stamps else None

    def count_site_events_since(self, domain, since):
        return 0  # pas de limitation de débit dans les tests

    def list_site_events(self, domain, start, end):
        rows = [
            dict(event)
            for event in self.site_events
            if event["domain"] == domain and start <= event["ts"] < end
        ]
        return sorted(rows, key=lambda event: (event["ts"], event["id"]))

    def list_bot_content_rows(self, domain, start, end):
        return [dict(row) for row in self.bot_rows]


def _mailbox_row(mailbox_id, org_id, address, display_name, state="active"):
    """Ligne `mailboxes` d'essai (état actif par défaut, comme la migration 006)."""
    return {
        "id": mailbox_id,
        "org_id": org_id,
        "address": address,
        "display_name": display_name,
        "state": state,
        "created_at": None,
        "provisioned_at": None,
        "suspended_at": None,
        "last_error": None,
        "stalwart_account_id": None,
        "op_token": "",
        "permissions_before_suspend": None,
        "credentials_encrypted": "",
    }


def _public_document(doc):
    return {
        "id": doc["id"],
        "doc_type": doc["doc_type"],
        "title": doc["title"],
        "period_start": doc.get("period_start"),
        "period_end": doc.get("period_end"),
        "amount_cents": doc.get("amount_cents"),
        "status": doc.get("status", "ready"),
        "created_at": doc.get("created_at", "2026-12-07T08:00:00Z"),
    }


# --- Fixtures --------------------------------------------------------------

@pytest.fixture()
def admin_user():
    return {
        "id": 1,
        "email": "admin@pierre-ai.fr",
        "full_name": "Enzo (Super Admin)",
        "role": "admin",
        "org_id": None,
        "org_name": None,
        "domain": None,
        "plan": None,
        "password_hash": hash_password(ADMIN_PASSWORD),
        "password": ADMIN_PASSWORD,
    }


@pytest.fixture()
def client_user():
    return {
        "id": 2,
        "email": "direction@hotel-a.localhost",
        "full_name": "Direction Hôtel A",
        "role": "client",
        # Administratrice de l'hôtel : ses droits dérivent du rôle (toutes les
        # permissions de son organisation), pas d'une liste stockée.
        "org_role": "admin",
        "status": "active",
        "org_id": ORG_HOTEL_A["id"],
        "org_name": ORG_HOTEL_A["name"],
        "domain": ORG_HOTEL_A["domain"],
        "plan": ORG_HOTEL_A["plan"],
        "password_hash": hash_password(CLIENT_PASSWORD),
        "password": CLIENT_PASSWORD,
    }


@pytest.fixture()
def fake_repo(admin_user, client_user):
    repo = FakeRepo()
    repo.add_user(admin_user)
    repo.add_user(client_user)
    repo.documents = [
        {
            "id": 1,
            "org_id": 1,
            "doc_type": "weekly_report",
            "title": "Bilan semaine 49",
            "period_start": "2026-11-30",
            "period_end": "2026-12-06",
            "amount_cents": None,
            "status": "ready",
            "created_at": "2026-12-07T08:00:00Z",
        },
        {
            "id": 2,
            "org_id": 1,
            "doc_type": "invoice",
            "title": "Facture Novembre",
            "period_start": "2026-11-01",
            "period_end": "2026-11-30",
            "amount_cents": 9900,
            "status": "pending",
            "created_at": "2026-12-01T08:00:00Z",
        },
        {
            "id": 3,
            "org_id": 2,
            "doc_type": "invoice",
            "title": "Facture Resto B",
            "period_start": "2026-11-01",
            "period_end": "2026-11-30",
            "amount_cents": 4900,
            "status": "paid",
            "created_at": "2026-12-01T08:00:00Z",
        },
    ]
    repo.daily_rows = [
        {"day": "2026-12-06", "crawls": 3, "live_fetches": 1, "referrals": 0, "errors_404": 0},
        {"day": "2026-12-07", "crawls": 5, "live_fetches": 3, "referrals": 1, "errors_404": 1},
    ]
    return repo


@pytest.fixture()
def client(fake_repo):
    fastapi_app.dependency_overrides[get_repo] = lambda: fake_repo
    with TestClient(fastapi_app) as test_client:
        yield test_client
    fastapi_app.dependency_overrides.clear()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
