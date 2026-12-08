"""Tranche verticale T04 — circuit réel FastAPI → Stalwart → destinataire de capture.

Test d'intégration « live » : il exige la pile démarrée (`docker compose up -d`) et le
jeu de données chargé (`python -m fixtures reset`). Il est **désactivé par défaut** pour
que `./scripts/verify.sh` reste entièrement hors réseau. Actif uniquement avec `MAIL_E2E=1`.

    MAIL_E2E=1 pytest services/api/tests/test_e2e_mail.py

Le parcours prouvé : ouvrir la Réception, lire un message réel, répondre depuis l'adresse
d'origine, enregistrer le brouillon, envoyer au destinataire local, puis retrouver le
message (une seule copie) dans Envoyés et dans la boîte de capture — le tout réellement
persisté côté Stalwart (chaque étape relit via l'API). Un envoi refusé conserve le
brouillon, preuve que l'utilisateur retrouve son travail en cas d'échec du transport.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import pytest

from app.services.jmap_client import JMAPClient

pytestmark = pytest.mark.skipif(
    os.environ.get("MAIL_E2E") != "1",
    reason="test live : définir MAIL_E2E=1 avec la pile démarrée et les fixtures chargées",
)

API_URL = os.environ.get("MAIL_E2E_API_URL", "http://localhost:8001")
SESSION_URL = os.environ.get("MAIL_E2E_SESSION_URL", "http://localhost:8090/jmap/session")
TIMEOUT = httpx.Timeout(30.0, connect=5.0)
ORIGINAL_SUBJECT = "Confirmation de réservation — Chambre 12"

# Identités du jeu de données (T02).
CLIENT_EMAIL = "direction@hotel-a.localhost"
CLIENT_PASSWORD = "hotel1234"
MAILBOX_ADDRESS = "contact@hotel-a.localhost"
CAPTURE_ADDRESS = os.environ.get(
    "MAIL_E2E_CAPTURE_ADDRESS", "boite@capture.localhost"
)
CAPTURE_PASSWORD = os.environ.get("MAIL_E2E_CAPTURE_PASSWORD", "CaptureTest123!")


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _folder_id(api: httpx.AsyncClient, token: str, mailbox_id: int, role: str) -> str:
    response = await api.get(
        "/api/mail/folders", params={"mailbox_id": mailbox_id}, headers=_headers(token)
    )
    assert response.status_code == 200, response.text
    return next(folder["id"] for folder in response.json() if folder["role"] == role)


async def _threads(
    api: httpx.AsyncClient, token: str, mailbox_id: int, folder_id: str, **params
):
    response = await api.get(
        "/api/mail/threads",
        params={"mailbox_id": mailbox_id, "folder_id": folder_id, **params},
        headers=_headers(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _scenario() -> None:
    # Le marqueur reste dans le corps : l'objet demeure la vraie réponse « Re: … » pour
    # que Stalwart rattache le message au fil d'origine (regroupement par objet normalisé).
    marker = uuid.uuid4().hex[:12]
    reply_subject = f"Re: {ORIGINAL_SUBJECT}"
    reply_html = f"<p>Merci, c'est noté.</p><p>Réf. réponse {marker}</p>"

    async with httpx.AsyncClient(base_url=API_URL, timeout=TIMEOUT) as api:
        login = await api.post(
            "/api/auth/login",
            json={"email": CLIENT_EMAIL, "password": CLIENT_PASSWORD},
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]

        accounts = (await api.get("/api/mail/accounts", headers=_headers(token))).json()
        mailbox = next(box for box in accounts if box["address"] == MAILBOX_ADDRESS)
        mailbox_id = mailbox["id"]

        inbox = await _folder_id(api, token, mailbox_id, "inbox")
        sent = await _folder_id(api, token, mailbox_id, "sent")
        drafts = await _folder_id(api, token, mailbox_id, "drafts")

        # 1) Ouvrir la Réception et lire un message réel.
        listing = await _threads(api, token, mailbox_id, inbox)
        target = next(
            item for item in listing["items"] if ORIGINAL_SUBJECT in item["subject"]
        )
        detail = (
            await api.get(
                f"/api/mail/threads/{target['thread_id']}",
                params={"mailbox_id": mailbox_id},
                headers=_headers(token),
            )
        ).json()
        original = detail["messages"][0]
        assert original["from"]["email"] == "claire.dubois@example.com"
        message_id = original["id"]

        # 2) Répondre depuis l'adresse d'origine et enregistrer le brouillon.
        compose = {
            "mailbox_id": mailbox_id,
            "to": [CAPTURE_ADDRESS],
            "subject": reply_subject,
            "html_body": reply_html,
            "in_reply_to": message_id,
            # Clé d'idempotence propre à cette exécution : un seul envoi attendu.
            "client_key": f"e2e-{uuid.uuid4().hex}",
        }
        draft = await api.post("/api/mail/drafts", json=compose, headers=_headers(token))
        assert draft.status_code == 200, draft.text
        draft_id = draft.json()["draft_id"]
        assert draft.json()["status"] == "saved"

        # 3) Un envoi refusé conserve le travail (état explicite, brouillon intact).
        refused = await api.post(
            "/api/mail/send",
            json={**compose, "to": ["pas une adresse"], "draft_id": draft_id},
            headers=_headers(token),
        )
        assert refused.status_code == 422, refused.text
        assert "detail" in refused.json()
        kept = await _threads(api, token, mailbox_id, drafts, q=marker)
        assert kept["total"] == 1, "le brouillon doit rester dans Brouillons après un refus"

        # 4) Envoyer au destinataire local.
        submitted = await api.post(
            "/api/mail/send",
            json={**compose, "draft_id": draft_id},
            headers=_headers(token),
        )
        assert submitted.status_code == 201, submitted.text
        assert submitted.json()["status"] == "accepted"

        # 5) Rechargement : le fil envoyé, l'expéditeur d'origine, une seule copie.
        sent_listing = await _threads(api, token, mailbox_id, sent)
        sent_items = [item for item in sent_listing["items"] if item["subject"] == reply_subject]
        assert len(sent_items) == 1, sent_listing
        assert sent_items[0]["from"]["email"] == MAILBOX_ADDRESS
        # Le fil regroupe le message d'origine et sa réponse (même conversation).
        assert sent_items[0]["message_count"] >= 2

        # Le brouillon a bien été consommé.
        consumed = await _threads(api, token, mailbox_id, drafts, q=marker)
        assert consumed["total"] == 0

    # 6) Le destinataire local a réellement reçu une copie unique, du bon expéditeur.
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        capture = JMAPClient(http, CAPTURE_ADDRESS, CAPTURE_PASSWORD, SESSION_URL)
        folders = await capture.folders()
        capture_inbox = next(folder["id"] for folder in folders if folder["role"] == "inbox")
        query = await capture.email_query(
            capture_inbox, {"text": marker}, 0, 20, calculate_total=True
        )
        assert query["total"] == 1, query
        received = await capture.emails(query["ids"], ["id", "subject", "from", "to"])
        message = next(iter(received.values()))
        assert message["subject"] == reply_subject
        assert message["from"][0]["email"] == MAILBOX_ADDRESS


def test_vertical_slice_reception_to_sent_with_capture():
    asyncio.run(_scenario())
