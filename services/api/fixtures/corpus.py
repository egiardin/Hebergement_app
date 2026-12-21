"""Corpus de courrier du jeu de test (tâche T02).

Chaque scénario exigé par le cahier est produit ici, dans les boîtes de `dataset` :

- une boîte vide (Direction de l'Hôtel A) ;
- deux messages de même sujet « Facture » sans lien entre eux (fils distincts) ;
- un fil à plusieurs réponses (même fil formé par `references`) ;
- un message texte seul ;
- un message HTML accentué contenant une citation ;
- deux libellés (« Urgent », « Clients ») appliqués à un message ;
- un brouillon dans les Brouillons ;
- une image intégrée (partie `inline` référencée par `cid:` dans le HTML) ;
- une pièce jointe PDF.

La commande `corpus` purge d'abord les boîtes concernées : elle est donc rejouable et
reproductible sans réinitialiser les comptes. Un lot volumineux se génère à la demande
(`--bulk N`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.services.jmap_client import JMAPClient, JMAPError

from . import assets, dataset, settings

PURGE_PAGE = 200
DESTROY_BATCH = 100
# Lot volumineux (T21) : Stalwart limite le débit des écritures trop rapprochées
# (HTTP 429 → `JMAPError("rateLimit")`). On regroupe donc les créations en un
# `Email/set` (une clé par message) et on reprend avec un délai doublant en cas de
# refus, au lieu d'écrire message par message.
BULK_BATCH = 100
RATE_LIMIT_ATTEMPTS = 5

INBOX = "inbox"
DRAFTS = "drafts"

HOTEL_A_FROM = f"contact@{dataset.HOTEL_A.domain}"
HOTEL_B_FROM = f"direction@{dataset.HOTEL_B.domain}"
RESERVATIONS_FROM = f"reservations@{dataset.HOTEL_A.domain}"

# Libellés attendus par le cahier des charges.
LABEL_URGENT = "Urgent"
LABEL_CLIENTS = "Clients"


class SeedError(RuntimeError):
    """Échec de fabrication du corpus (import ou libellé refusé par Stalwart)."""


async def _email_set(client: JMAPClient, **arguments: Any) -> dict[str, Any]:
    """`Email/set` avec reprise sur `rateLimit` (délai doublant, lot volumineux T21)."""
    delay = 0.5
    for attempt in range(RATE_LIMIT_ATTEMPTS):
        try:
            return await client.call("Email/set", **arguments)
        except JMAPError as exc:
            if exc.kind != "rateLimit" or attempt == RATE_LIMIT_ATTEMPTS - 1:
                raise
            await asyncio.sleep(delay)
            delay *= 2
    raise SeedError("Reprise épuisée sur rateLimit.")  # inatteignable (boucle exhaustive)


@dataclass(frozen=True)
class Contact:
    email: str
    name: str | None = None

    def as_jmap(self) -> dict[str, str]:
        return {"email": self.email, **({"name": self.name} if self.name else {})}


def build_message(
    *,
    mailbox_ids: Mapping[str, bool],
    sender: Contact,
    to: Sequence[Contact],
    subject: str,
    text: str | None = None,
    html: str | None = None,
    keywords: Mapping[str, bool] | None = None,
    attachments: Sequence[Mapping[str, Any]] = (),
    message_id: str | None = None,
    in_reply_to: Sequence[str] = (),
) -> dict[str, Any]:
    """Construit un objet `Email/set create` conforme à JMAP (fonction pure, testable)."""
    body_values: dict[str, dict[str, str]] = {}
    message: dict[str, Any] = {
        "mailboxIds": dict(mailbox_ids),
        "keywords": {"$seen": True, **dict(keywords or {})},
        "from": [sender.as_jmap()],
        "to": [contact.as_jmap() for contact in to],
        "subject": subject,
    }
    if message_id:
        message["messageId"] = [message_id]
    if in_reply_to:
        message["inReplyTo"] = list(in_reply_to)
        message["references"] = list(in_reply_to)
    if text is not None:
        body_values["text"] = {"value": text}
        message["textBody"] = [{"partId": "text", "type": "text/plain"}]
    if html is not None:
        body_values["html"] = {"value": html}
        message["htmlBody"] = [{"partId": "html", "type": "text/html"}]
    if body_values:
        message["bodyValues"] = body_values
    if attachments:
        message["attachments"] = [dict(attachment) for attachment in attachments]
    return message


class SeedMailbox:
    """Enveloppe de test : import de messages, libellés et purge sur une boîte Stalwart."""

    def __init__(self, client: JMAPClient, address: str):
        self.client = client
        self.address = address
        self._roles: dict[str, str] = {}

    async def role_id(self, role: str) -> str:
        if not self._roles:
            self._roles = {
                folder["role"]: folder["id"]
                for folder in await self.client.folders()
                if folder.get("role")
            }
        if role not in self._roles:
            raise SeedError(f"Aucun dossier de rôle {role!r} pour {self.address}")
        return self._roles[role]

    async def label_id(self, name: str) -> str:
        """Retourne (ou crée) un dossier-libellé sans rôle. Idempotent."""
        for folder in await self.client.folders():
            if folder["name"] == name and not folder.get("role"):
                return folder["id"]
        result = await self.client.call(
            "Mailbox/set", create={"label": {"name": name, "parentId": None}}
        )
        created = (result.get("created") or {}).get("label")
        if not created:
            raise SeedError(f"Création du libellé {name!r} refusée pour {self.address}")
        return created["id"]

    async def attach(
        self, content: bytes, media_type: str, name: str, *, inline: bool = False
    ) -> dict[str, Any]:
        uploaded = await self.client.upload(content, media_type, len(content))
        part: dict[str, Any] = {
            "blobId": uploaded["blobId"],
            "type": media_type,
            "name": name,
            "size": uploaded["size"],
        }
        if inline:
            part["disposition"] = "inline"
            part["cid"] = assets.INLINE_IMAGE_CID
        else:
            part["disposition"] = "attachment"
        return part

    async def add(self, message: Mapping[str, Any]) -> str:
        result = await self.client.call("Email/set", create={"new": dict(message)})
        created = (result.get("created") or {}).get("new")
        if not created:
            raise SeedError(
                f"Import refusé pour {self.address} : {result.get('notCreated')}"
            )
        return created["id"]

    async def add_many(self, messages: Sequence[Mapping[str, Any]]) -> int:
        """Importe plusieurs messages en un seul `Email/set` (une clé `m<n>` par message)."""
        create = {
            f"m{index}": dict(message) for index, message in enumerate(messages, 1)
        }
        result = await _email_set(self.client, create=create)
        refused = result.get("notCreated") or {}
        if refused:
            first = next(iter(refused.values()))
            raise SeedError(
                f"Import en lot refusé pour {self.address} : {first.get('type')}"
            )
        return len(result.get("created") or {})

    async def purge(self) -> int:
        """Supprime tout le courrier de la boîte. Retourne le nombre de messages retirés."""
        seen: set[str] = set()
        ids: list[str] = []
        for folder in await self.client.folders():
            position = 0
            while True:
                result = await self.client.call(
                    "Email/query",
                    filter={"inMailbox": folder["id"]},
                    position=position,
                    limit=PURGE_PAGE,
                )
                batch = result.get("ids") or []
                for message_id in batch:
                    if message_id not in seen:
                        seen.add(message_id)
                        ids.append(message_id)
                if len(batch) < PURGE_PAGE:
                    break
                position += len(batch)
        for start in range(0, len(ids), DESTROY_BATCH):
            await _email_set(self.client, destroy=ids[start : start + DESTROY_BATCH])
        return len(ids)


@dataclass
class CorpusReport:
    purged: dict[str, int] = field(default_factory=dict)
    created: dict[str, int] = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)
    bulk: int = 0

    @property
    def created_total(self) -> int:
        return sum(self.created.values())


# --- Scénarios --------------------------------------------------------------------


async def _seed_reception(box: SeedMailbox, report: CorpusReport) -> None:
    """Boîte principale : un exemplaire de chaque scénario du cahier."""
    inbox = await box.role_id(INBOX)
    drafts = await box.role_id(DRAFTS)
    guest = Contact("claire.dubois@example.com", "Claire Dubois")
    closed = Contact(HOTEL_A_FROM, "Réception Hôtel A")

    # 1) Message texte seul.
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=guest,
        to=[closed],
        subject="Confirmation de réservation — Chambre 12",
        text=(
            "Bonjour,\n\n"
            "Je confirme notre arrivée le 12 décembre pour deux nuits.\n"
            "Merci de préparer la chambre 12.\n\nClaire Dubois"
        ),
        message_id="confirmation-chambre-12@pierre.localhost",
    ))

    # 2) Message HTML avec accents et citation.
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("support@voyage-sud.fr", "Service Clients Voyage Sud"),
        to=[closed],
        subject="Votre séjour du 12 au 15 décembre",
        html=(
            "<p>Bonjour,</p>"
            "<p>Voici le récapitulatif de votre séjour <strong>déjà confirmé</strong> "
            "à l'Hôtel A : arrivée le 12, départ le 15.</p>"
            "<blockquote>« Je souhaite un étage calme, loin de l'ascenseur. »"
            "<br>— extrait de votre demande précédente</blockquote>"
            "<p>Bien à vous,<br>Service Clients</p>"
        ),
        message_id="sejour-12-15@pierre.localhost",
    ))

    # 3) Fil à plusieurs réponses (même fil via references).
    root = "petit-dejeuner-1@pierre.localhost"
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=guest,
        to=[closed],
        subject="Question sur le petit-déjeuner",
        text="Bonjour, le petit-déjeuner est-il servi tôt le dimanche ?\nMerci.",
        message_id=root,
    ))
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=guest,
        to=[closed],
        subject="Re: Question sur le petit-déjeuner",
        text="Précision : nous partons à 7 h 30, serait-ce compatible ?",
        message_id="petit-dejeuner-2@pierre.localhost",
        in_reply_to=[root],
    ))
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("claire.dubois@example.com", "Claire Dubois"),
        to=[closed],
        subject="Re: Question sur le petit-déjeuner",
        text="Merci pour votre retour, c'est parfait pour nous.",
        message_id="petit-dejeuner-3@pierre.localhost",
        in_reply_to=[root, "petit-dejeuner-2@pierre.localhost"],
    ))

    # 4) Deux sujets identiques, sans lien entre eux (fils distincts).
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("compta@fournisseur-a.fr", "Fournisseur A"),
        to=[closed],
        subject="Facture",
        text="Bonjour, veuillez trouver ci-joint notre facture n° A-2026-114.\nCordialement.",
        message_id="facture-a@pierre.localhost",
    ))
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("facturation@fournisseur-b.fr", "Fournisseur B"),
        to=[closed],
        subject="Facture",
        text="Bonjour, la facture n° B-2026-058 reste en attente de règlement.\nMerci d'avance.",
        message_id="facture-b@pierre.localhost",
    ))

    # 5) Image intégrée + 6) pièce jointe PDF.
    banner = await box.attach(
        assets.banner_png(), "image/png", assets.INLINE_IMAGE_NAME, inline=True
    )
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact(f"plan@{dataset.HOTEL_A.domain}", "Accueil Hôtel A"),
        to=[closed],
        subject="Plan d'accès à l'hôtel",
        html=(
            "<p>Bonjour,</p>"
            "<p>Voici le plan d'accès :</p>"
            f'<p><img src="cid:{assets.INLINE_IMAGE_CID}" alt="Plan d\'accès"></p>'
            "<p>À bientôt.</p>"
        ),
        attachments=[banner],
        message_id="plan-acces@pierre.localhost",
    ))
    contract = await box.attach(
        assets.contract_pdf(), "application/pdf", assets.CONTRACT_NAME
    )
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=closed,
        to=[guest],
        subject="Contrat de séjour",
        text="Bonjour, vous trouverez le contrat de séjour en pièce jointe.",
        attachments=[contract],
        message_id="contrat-sejour@pierre.localhost",
    ))

    # 7) Deux libellés appliqués à un message.
    urgent = await box.label_id(LABEL_URGENT)
    clients = await box.label_id(LABEL_CLIENTS)
    report.labels = [LABEL_CLIENTS, LABEL_URGENT]
    await box.add(build_message(
        mailbox_ids={inbox: True, urgent: True, clients: True},
        sender=Contact("groupe@lesamis.fr", "Association Les Amis"),
        to=[closed],
        subject="Demande urgente — séminaire de 40 personnes",
        text=(
            "Bonjour,\n\nNous cherchons une salle et 20 chambres pour un séminaire.\n"
            "Merci de nous répondre rapidement.\n\nL'association Les Amis"
        ),
        message_id="seminaire-40@pierre.localhost",
    ))

    # 8) Un brouillon.
    await box.add(build_message(
        mailbox_ids={drafts: True},
        sender=closed,
        to=[guest],
        subject="Réponse — disponibilités de juillet",
        text="Bonjour, voici nos disponibilités pour juillet… (brouillon à compléter)",
        keywords={"$draft": True},
    ))

    report.created[box.address] = 9


async def _seed_reservations(box: SeedMailbox, report: CorpusReport) -> None:
    """Deuxième adresse de l'Hôtel A : prouve la séparation des boîtes d'une même organisation."""
    inbox = await box.role_id(INBOX)
    closed = Contact(RESERVATIONS_FROM, "Réservations Hôtel A")
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("seminaire@grandcompte.fr", "Grand Compte SA"),
        to=[closed],
        subject="Demande de devis — séminaire de 40 personnes",
        text="Bonjour, pouvez-vous nous transmettre un devis pour un séminaire de 40 personnes ?",
        message_id="devis-seminaire@pierre.localhost",
    ))
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("vacances@famille-martin.fr", "Famille Martin"),
        to=[closed],
        subject="Disponibilités juillet",
        text="Bonjour, avez-vous des disponibilités la première semaine de juillet ?",
        message_id="dispos-juillet@pierre.localhost",
    ))
    report.created[box.address] = 2


async def _seed_hotel_b(box: SeedMailbox, report: CorpusReport) -> None:
    """Seule adresse de l'Hôtel B : prouve l'isolation entre organisations."""
    inbox = await box.role_id(INBOX)
    closed = Contact(HOTEL_B_FROM, "Direction Hôtel B")
    await box.add(build_message(
        mailbox_ids={inbox: True},
        sender=Contact("bienvenue@pierre-ai.fr", "Pierre Workspace"),
        to=[closed],
        subject="Bienvenue sur la messagerie Hôtel B",
        text="Bonjour, votre boîte de messagerie Hôtel B est prête.",
        message_id="bienvenue-hotel-b@pierre.localhost",
    ))
    report.created[box.address] = 1


async def _seed_bulk(box: SeedMailbox, report: CorpusReport, count: int) -> None:
    """Lot volumineux généré à la demande dans la Réception de l'Hôtel A.

    Les messages sont créés par paquets (`BULK_BATCH`) en un `Email/set` chacun :
    assez peu d'écritures pour rester sous le `rateLimit` de Stalwart, tout en
    restant déterministe (sujets et `Message-ID` indexés).
    """
    inbox = await box.role_id(INBOX)
    closed = Contact(HOTEL_A_FROM, "Réception Hôtel A")
    created = 0
    index = 0
    while created < count:
        batch = min(BULK_BATCH, count - created)
        messages = []
        for _ in range(batch):
            index += 1
            messages.append(build_message(
                mailbox_ids={inbox: True},
                sender=Contact(f"lot-{index}@exemple.test", f"Expéditeur {index}"),
                to=[closed],
                subject=f"Lot — message {index}",
                text=f"Message {index} du lot volumineux généré à la demande.",
                message_id=f"lot-{index}@pierre.localhost",
            ))
        created += await box.add_many(messages)
    report.created[box.address] = report.created.get(box.address, 0) + created
    report.bulk = created


# --- Orchestration ----------------------------------------------------------------


def sessions(
    http: httpx.AsyncClient, session_url: str | None = None
) -> dict[str, SeedMailbox]:
    url = session_url or settings.MAILBOX_SESSION_URL
    return {
        address: SeedMailbox(
            JMAPClient(http, address, settings.MAILBOX_PASSWORD, url),
            address,
        )
        for address in dataset.mailbox_addresses()
    }


async def seed(
    http: httpx.AsyncClient,
    *,
    log=print,
    bulk: int = 0,
    reset: bool = True,
    session_url: str | None = None,
) -> CorpusReport:
    """Remplit le corpus. `reset=True` purge les boîtes touchées pour rester reproductible."""
    report = CorpusReport()
    boxes = sessions(http, session_url)

    for address, box in boxes.items():
        if reset:
            report.purged[address] = await box.purge()

    await _seed_reception(boxes[HOTEL_A_FROM], report)
    await _seed_reservations(boxes[RESERVATIONS_FROM], report)
    await _seed_hotel_b(boxes[HOTEL_B_FROM], report)
    # La Direction de l'Hôtel A reste volontairement vide (exigence T02).
    log(f"🗂️  Boîte laissée vide : {dataset.HOTEL_A.mailboxes[2].address}")

    if bulk > 0:
        await _seed_bulk(boxes[HOTEL_A_FROM], report, bulk)

    for address, count in report.created.items():
        log(f"✉️  {address} : {count} message(s)")
    if report.labels:
        log(f"🏷️  Libellés : {', '.join(report.labels)}")
    if report.bulk:
        log(f"📦 Lot volumineux : {report.bulk} message(s)")
    log(f"✅ Corpus prêt : {report.created_total} message(s) au total.")
    return report


__all__ = [
    "Contact",
    "CorpusReport",
    "SeedError",
    "SeedMailbox",
    "build_message",
    "seed",
    "sessions",
    "LABEL_CLIENTS",
    "LABEL_URGENT",
]
