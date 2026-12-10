"""Fixtures partagées des tests de l'API Lot 2.

On injecte un faux dépôt (FakeRepo) via `app.dependency_overrides[get_repo]`,
ce qui permet de tester toute la logique de routage, d'authentification et de
permissions sans base PostgreSQL ni Docker.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest
from fastapi.testclient import TestClient

from app.deps import get_repo
from app.main import app as fastapi_app
from app.security import hash_password

# --- Jeux de données de référence -----------------------------------------

ORG_HOTEL_A = {
    "id": 1,
    "name": "Hôtel A",
    "domain": "hotel-a.localhost",
    "plan": "heberge",
}
ORG_RESTO_B = {
    "id": 2,
    "name": "Resto B",
    "domain": "resto-b.localhost",
    "plan": "analyse",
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
        self.orgs = {ORG_HOTEL_A["id"]: ORG_HOTEL_A, ORG_RESTO_B["id"]: ORG_RESTO_B}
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
                {"id": 1, "address": "contact@hotel-a.localhost", "display_name": "Réception"},
                {"id": 2, "address": "reservations@hotel-a.localhost", "display_name": "Réservations"},
                {"id": 3, "address": "direction@hotel-a.localhost", "display_name": "Direction"},
            ],
            2: [],
        }
        self.grants: dict[int, set[int]] = {}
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
                "mailbox_ids": sorted(self.grants.get(user["id"], set())),
            }
            for user in self.users_by_id.values()
            if user.get("org_id") == org_id
        ]
        return sorted(users, key=lambda item: item["id"])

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

    def get_org(self, org_id):
        return self.orgs.get(org_id)

    def list_orgs_with_stats(self, days=7):
        return self.org_stats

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
