"""Client asynchrone JMAP Core et Mail pour un compte Stalwart."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterable, Mapping
from typing import Any
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

DEFAULT_SESSION_URL = "http://stalwart:8080/jmap/session"
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SUBMISSION = "urn:ietf:params:jmap:submission"
# Règles de classement (T17) : scripts Sieve côté serveur (RFC 9661).
SIEVE = "urn:ietf:params:jmap:sieve"
# Répondeur d'absence (T17) : singleton `VacationResponse` (RFC 9073).
VACATION = "urn:ietf:params:jmap:vacationresponse"

# Synchronisation (T18) : types JMAP suivis pour la fraîcheur des vues. `Mailbox`
# porte dossiers, libellés et compteurs ; `Email` les messages et mots-clés
# (étoile, lu) ; `Thread` les fils ; `EmailSubmission` les envois retenus. L'ordre
# est stable pour que les états se comparent d'un appel à l'autre.
SYNC_TYPES = ("Mailbox", "Email", "Thread", "EmailSubmission")

logger = logging.getLogger(__name__)

JMAP_ID = re.compile(r"[A-Za-z0-9_-]{1,255}")
TEMPLATE_VARIABLE = re.compile(r"\{([^{}]+)\}")

FOLDER_PROPERTIES = [
    "id", "name", "role", "parentId", "unreadEmails", "totalEmails",
]

SUBMISSION_PROPERTIES = [
    "id", "identityId", "emailId", "threadId", "sendAt", "undoStatus", "envelope",
]

SIEVE_PROPERTIES = ["id", "name", "blobId", "isActive"]

VACATION_PROPERTIES = [
    "id", "isEnabled", "fromDate", "toDate", "subject", "textBody", "htmlBody",
]


def submission_envelope(
    address: str | None,
    *,
    hold_for: int | None = None,
    hold_until: str | None = None,
) -> dict[str, Any] | None:
    """`envelope` d'une soumission retenue (RFC 4865 FUTURERELEASE).

    La mise en attente passe par les paramètres SMTP de `mailFrom` : `HOLDUNTIL`
    (date UTC) ou `HOLDFOR` (secondes). Une `sendAt` en propriété de premier
    niveau de `EmailSubmission/set` serait rejetée par Stalwart
    (`invalidProperties`). Aucun des deux ⇒ envoi immédiat, `None`.
    """
    if hold_until is None and hold_for is None:
        return None
    if not address:
        raise JMAPError("invalidProperties")
    parameters = (
        {"HOLDUNTIL": hold_until}
        if hold_until is not None
        else {"HOLDFOR": str(hold_for)}
    )
    return {"mailFrom": {"email": address, "parameters": parameters}}


class JMAPError(Exception):
    def __init__(self, kind: str, *, uncertain: bool = False):
        super().__init__(kind)
        self.kind = kind
        self.uncertain = uncertain


class JMAPClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        principal: str,
        password: str,
        session_url: str = DEFAULT_SESSION_URL,
        endpoint_origin: str | None = None,
    ):
        self.http = http
        self.auth = httpx.BasicAuth(principal, password)
        self.session_url = session_url
        # Sans surcharge explicite, on réécrit les endpoints annoncés par Stalwart
        # vers l'origine réellement joignable (celle de la session).
        self.endpoint_origin = endpoint_origin or self._session_origin(session_url)
        self._session: dict[str, Any] | None = None

    @staticmethod
    def _session_origin(session_url: str) -> str | None:
        """Origine par défaut des endpoints JMAP : celle du serveur qui sert la session.

        Stalwart peut annoncer un `apiUrl`/`uploadUrl`/`downloadUrl` sur son URL
        publique (`STALWART_PUBLIC_URL`), injoignable depuis le conteneur api. On
        réécrit donc l'origine vers celle de `session_url` (ex. `http://stalwart:8080`),
        sauf si `JMAP_ENDPOINT_ORIGIN` fournit une origine explicite.
        """
        parts = urlsplit(session_url)
        if parts.scheme in {"http", "https"} and parts.hostname:
            return urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        return None

    @staticmethod
    def _checked_url(url: str) -> str:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
        ):
            raise JMAPError("invalidEndpoint")
        return url

    def _url(self, template: str, **variables: str) -> str:
        def expand(match: re.Match[str]) -> str:
            try:
                return ",".join(
                    quote(variables[name], safe="")
                    for name in match.group(1).split(",")
                )
            except KeyError as exc:
                raise JMAPError("invalidEndpoint") from exc

        path = TEMPLATE_VARIABLE.sub(expand, template)
        if "{" in path or "}" in path:
            raise JMAPError("invalidEndpoint")

        url = self._checked_url(urljoin(self.session_url, path))
        if self.endpoint_origin:
            origin = urlsplit(self._checked_url(self.endpoint_origin))
            if origin.path not in {"", "/"} or origin.query:
                raise JMAPError("invalidEndpoint")
            parts = urlsplit(url)
            url = urlunsplit(
                (origin.scheme, origin.netloc, parts.path, parts.query, "")
            )
        return url

    @staticmethod
    def _log_call(
        method: str,
        url: str,
        started: float,
        outcome: str,
        status: int | None = None,
    ) -> None:
        """Trace agrégée d'un appel JMAP : méthode, cible, résultat, durée.

        On n'enregistre que le **chemin** de l'URL (jamais la requête ni les
        en-têtes) : de quoi corréler durée et résultat sans exposer de secrets.
        """
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.info(
            "jmap %s %s outcome=%s status=%s duration_ms=%s",
            method,
            urlsplit(url).path or "/",
            outcome,
            status if status is not None else "-",
            duration_ms,
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        stream: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        started = time.perf_counter()
        try:
            request = self.http.build_request(method, url, **kwargs)
            response = await self.http.send(
                request,
                auth=self.auth,
                stream=stream,
                follow_redirects=False,
            )
        except httpx.TimeoutException as exc:
            self._log_call(method, url, started, "timeout")
            raise JMAPError("timeout", uncertain=True) from exc
        except httpx.RequestError as exc:
            self._log_call(method, url, started, "unavailable")
            raise JMAPError("unavailable", uncertain=True) from exc

        if response.is_success:
            self._log_call(method, url, started, "ok", response.status_code)
            return response

        await response.aclose()
        kind = {
            401: "authentication",
            403: "forbidden",
            404: "notFound",
            413: "tooLarge",
            429: "rateLimit",
        }.get(response.status_code, "httpError")
        self._log_call(method, url, started, kind, response.status_code)
        raise JMAPError(kind, uncertain=response.status_code >= 500)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise JMAPError("invalidResponse", uncertain=True) from exc
        if not isinstance(data, dict):
            raise JMAPError("invalidResponse", uncertain=True)
        return data

    async def session(self) -> dict[str, Any]:
        if self._session is None:
            response = await self._request("GET", self._checked_url(self.session_url))
            data = self._json(response)
            capabilities = data.get("capabilities") or {}
            account_id = (data.get("primaryAccounts") or {}).get(MAIL)
            if CORE not in capabilities or MAIL not in capabilities:
                raise JMAPError("mailUnavailable")
            if not isinstance(account_id, str) or not JMAP_ID.fullmatch(account_id):
                raise JMAPError("authentication")
            for key in ("apiUrl", "uploadUrl", "downloadUrl"):
                if not isinstance(data.get(key), str) or not data[key]:
                    raise JMAPError("invalidResponse")
            self._session = data
        return self._session

    async def _call(
        self,
        method: str,
        arguments: dict[str, Any],
        *,
        submission: bool = False,
        sieve: bool = False,
        vacation: bool = False,
    ) -> tuple[dict[str, Any], list]:
        session = await self.session()
        using = [CORE, MAIL]
        if submission:
            if SUBMISSION not in session["capabilities"]:
                raise JMAPError("submissionUnavailable")
            using.append(SUBMISSION)
        if sieve:
            if SIEVE not in session["capabilities"]:
                raise JMAPError("sieveUnavailable")
            using.append(SIEVE)
        if vacation:
            if VACATION not in session["capabilities"]:
                raise JMAPError("vacationUnavailable")
            using.append(VACATION)

        account_id = session["primaryAccounts"][MAIL]
        payload = {
            "using": using,
            "methodCalls": [[method, {"accountId": account_id, **arguments}, "0"]],
        }
        response = await self._request(
            "POST", self._url(session["apiUrl"]), json=payload
        )
        calls = self._json(response).get("methodResponses")
        if not isinstance(calls, list) or not calls:
            raise JMAPError("invalidResponse", uncertain=True)
        first = calls[0]
        if not isinstance(first, list) or len(first) != 3:
            raise JMAPError("invalidResponse", uncertain=True)
        name, result, call_id = first
        if call_id != "0" or not isinstance(result, dict):
            raise JMAPError("invalidResponse", uncertain=True)
        if name == "error":
            raise JMAPError(result.get("type") or "methodError")
        if name != method or result.get("accountId") != account_id:
            raise JMAPError("invalidResponse", uncertain=True)
        return result, calls[1:]

    async def call(self, method: str, **arguments: Any) -> dict[str, Any]:
        result, _ = await self._call(method, arguments)
        return result

    async def _get(
        self, method: str, ids: list[str], **arguments: Any
    ) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        session = await self.session()
        maximum = session["capabilities"][CORE].get("maxObjectsInGet", 256)
        if type(maximum) is not int or maximum < 1:
            raise JMAPError("invalidResponse")

        objects = {}
        ids = list(dict.fromkeys(ids))
        for start in range(0, len(ids), maximum):
            result = await self.call(
                method, ids=ids[start : start + maximum], **arguments
            )
            objects.update({item["id"]: item for item in result["list"]})
        return objects

    async def folders(self) -> list[dict[str, Any]]:
        result = await self.call(
            "Mailbox/get", ids=None, properties=FOLDER_PROPERTIES
        )
        return result["list"]

    async def create_label(
        self, name: str, parent_id: str | None = None
    ) -> dict[str, Any]:
        """Crée un libellé : une boîte JMAP sans rôle, éventuellement imbriquée."""
        message: dict[str, Any] = {"name": name, "isSubscribed": True}
        if parent_id is not None:
            message["parentId"] = parent_id
        result = await self.call("Mailbox/set", create={"label": message})
        created = self._set_item(result, "created", "label")
        if not isinstance(created.get("id"), str):
            raise JMAPError("invalidResponse", uncertain=True)
        return created

    async def create_role_mailbox(self, role: str, name: str) -> dict[str, Any]:
        """Crée une boîte à rôle standard (ex. `snoozed` = « En attente », T15).

        Stalwart ne fournit pas de dossier « En attente » : on le crée au premier
        usage, avec le rôle `snoozed` (draft-ietf-extra-email-snooze), pour que la
        vue soit un **vrai dossier** et non un simple filtre.
        """
        result = await self.call(
            "Mailbox/set",
            create={"folder": {"name": name, "role": role, "isSubscribed": True}},
        )
        created = self._set_item(result, "created", "folder")
        if not isinstance(created.get("id"), str):
            raise JMAPError("invalidResponse", uncertain=True)
        return created

    async def update_label(
        self,
        label_id: str,
        *,
        name: str | None = None,
        parent_id: str | None = None,
        move: bool = False,
    ) -> None:
        """Renomme (`name`) ou déplace (`parent_id`, avec `move=True`) un libellé."""
        patch: dict[str, Any] = {}
        if name is not None:
            patch["name"] = name
        if move:
            patch["parentId"] = parent_id
        if not patch:
            return
        result = await self.call("Mailbox/set", update={label_id: patch})
        self._set_item(result, "updated", label_id)

    async def destroy_mailboxes(self, ids: list[str]) -> dict[str, str | None]:
        """Supprime des boîtes (`Mailbox/set destroy`), échec par identifiant."""
        if not ids:
            return {}
        ceiling = await self._set_ceiling()
        outcome: dict[str, str | None] = {}
        unique = list(dict.fromkeys(ids))
        for start in range(0, len(unique), ceiling):
            chunk = unique[start : start + ceiling]
            result = await self.call("Mailbox/set", destroy=chunk)
            failed = result.get("notDestroyed") or {}
            for label_id in chunk:
                outcome[label_id] = (
                    (failed[label_id] or {}).get("type") or "setError"
                    if label_id in failed
                    else None
                )
        return outcome

    async def threads(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        return await self._get("Thread/get", ids, properties=["id", "emailIds"])

    async def emails(
        self, ids: list[str], properties: list[str], *, bodies: bool = False
    ) -> dict[str, dict[str, Any]]:
        arguments: dict[str, Any] = {"properties": properties}
        if bodies:
            arguments.update(
                fetchTextBodyValues=True,
                fetchHTMLBodyValues=True,
                bodyProperties=[
                    "partId", "blobId", "name", "type", "size", "cid", "disposition",
                ],
            )
        return await self._get("Email/get", ids, **arguments)

    async def message_source(self, message_id: str) -> tuple[str, str]:
        """Blob brut d'un message (RFC 8621 §4.1.1, propriété `blobId`) et objet.

        Alimente le téléchargement de l'original (`.eml`, T20) et le transfert
        d'un message en pièce jointe : on récupère les octets RFC 5322 tels que
        reçus, sans reconstruction.
        """
        message = (
            await self._get(
                "Email/get", [message_id], properties=["id", "blobId", "subject"]
            )
        ).get(message_id)
        blob_id = (message or {}).get("blobId")
        if not blob_id:
            raise JMAPError("notFound")
        return blob_id, (message.get("subject") or "")

    async def email_query(
        self,
        mailbox_filter: str | dict[str, Any],
        search_filter: dict[str, Any] | None,
        position: int,
        limit: int,
        *,
        calculate_total: bool,
        collapse_threads: bool = True,
    ) -> dict[str, Any]:
        """Interroge `Email/query` sur un dossier (`str`) ou un filtre JMAP (`dict`).

        Un identifiant de dossier est converti en `inMailbox` ; un filtre déjà
        construit (par exemple `NOT inMailbox corbeille`) est utilisé tel quel. Le
        filtre de recherche issu du parseur (`mail_search.to_jmap`) est combiné par
        un `AND` plutôt que fusionné à la condition, car un filtre peut être un
        opérateur (`NOT`, `OR`) et non un simple ensemble de champs.
        """
        base = (
            {"inMailbox": mailbox_filter}
            if isinstance(mailbox_filter, str)
            else dict(mailbox_filter)
        )
        conditions = [
            condition
            for condition in (base, search_filter)
            if condition
        ]
        if not conditions:
            query_filter: dict[str, Any] = {}
        elif len(conditions) == 1:
            query_filter = conditions[0]
        else:
            query_filter = {"operator": "AND", "conditions": conditions}
        return await self.call(
            "Email/query",
            filter=query_filter,
            sort=[{"property": "receivedAt", "isAscending": False}],
            collapseThreads=collapse_threads,
            position=position,
            limit=limit,
            calculateTotal=calculate_total,
        )

    async def find_by_message_id(self, value: str) -> dict[str, Any] | None:
        """Message portant cet en-tête `Message-ID` — trace d'idempotence d'envoi.

        Un envoi rejoué avec la même clé ne doit pas produire une seconde copie :
        on retrouve ici le message déjà créé pour cette intention. Best-effort :
        un serveur qui ne sait pas filtrer sur un en-tête rend la réconciliation
        impossible — on renvoie `None` plutôt que de faire échouer l'envoi.
        """
        try:
            result = await self.call(
                "Email/query",
                filter={"header": ["Message-ID", value]},
                collapseThreads=False,
                limit=1,
            )
        except JMAPError as exc:
            logger.warning("Réconciliation d’envoi indisponible (%s)", exc.kind)
            return None
        ids = result.get("ids") or []
        if not ids:
            return None
        return (await self.emails(ids, ["id", "keywords", "mailboxIds"])).get(ids[0])

    @staticmethod
    def _set_item(
        result: dict[str, Any], key: str, item_id: str
    ) -> dict[str, Any]:
        failure_keys = {
            "created": "notCreated",
            "updated": "notUpdated",
            "destroyed": "notDestroyed",
        }
        failed = (result.get(failure_keys[key]) or {}).get(item_id)
        if failed:
            raise JMAPError(failed.get("type") or "setError")
        items = result.get(key) or {}
        if item_id not in items:
            raise JMAPError("invalidResponse", uncertain=True)
        return (items[item_id] or {}) if isinstance(items, dict) else {}

    async def get_draft(self, draft_id: str) -> tuple[dict[str, Any], str]:
        result = await self.call(
            "Email/get",
            ids=[draft_id],
            properties=["id", "keywords", "attachments"],
            bodyProperties=["blobId", "name", "type"],
        )
        if not result["list"]:
            raise JMAPError("notFound")
        message = result["list"][0]
        if not (message.get("keywords") or {}).get("$draft"):
            raise JMAPError("notDraft")
        return message, result["state"]

    async def create_draft(
        self, message: dict[str, Any], *, if_in_state: str | None = None
    ) -> str:
        arguments: dict[str, Any] = {"create": {"draft": message}}
        if if_in_state is not None:
            arguments["ifInState"] = if_in_state
        result = await self.call("Email/set", **arguments)
        return self._set_item(result, "created", "draft")["id"]

    async def discard_draft(self, draft_id: str) -> None:
        try:
            _, state = await self.get_draft(draft_id)
            result = await self.call(
                "Email/set", ifInState=state, destroy=[draft_id]
            )
            self._set_item(result, "destroyed", draft_id)
        except JMAPError as exc:
            if exc.kind not in {"notFound", "notDraft"}:
                logger.warning("Nettoyage du brouillon JMAP différé (%s)", exc.kind)

    async def patch_email(self, message_id: str, patch: dict[str, Any]) -> None:
        result = await self.call("Email/set", update={message_id: patch})
        self._set_item(result, "updated", message_id)

    async def _set_ceiling(self) -> int:
        session = await self.session()
        maximum = session["capabilities"][CORE].get("maxObjectsInSet", 500)
        if type(maximum) is not int or maximum < 1:
            raise JMAPError("invalidResponse")
        return maximum

    async def patch_emails(
        self, updates: dict[str, dict[str, Any]]
    ) -> dict[str, str | None]:
        """Applique plusieurs correctifs en un `Email/set` par paquets.

        Renvoie, par identifiant, le type d'échec JMAP ou `None` si le message a
        bien été mis à jour. Un échec sur un message n'empêche pas les autres :
        Stalwart traite chaque `update` indépendamment.
        """
        if not updates:
            return {}
        ceiling = await self._set_ceiling()
        outcome: dict[str, str | None] = {}
        ids = list(updates)
        for start in range(0, len(ids), ceiling):
            chunk = {key: updates[key] for key in ids[start : start + ceiling]}
            result = await self.call("Email/set", update=chunk)
            failed = result.get("notUpdated") or {}
            applied = result.get("updated") or {}
            for message_id in chunk:
                if message_id in failed:
                    outcome[message_id] = (failed[message_id] or {}).get("type") or "setError"
                elif message_id in applied:
                    outcome[message_id] = None
                else:
                    outcome[message_id] = "invalidResponse"
        return outcome

    async def destroy_emails(self, ids: list[str]) -> dict[str, str | None]:
        """Supprime définitivement des messages (`destroy`), échec par message."""
        if not ids:
            return {}
        ceiling = await self._set_ceiling()
        outcome: dict[str, str | None] = {}
        unique = list(dict.fromkeys(ids))
        for start in range(0, len(unique), ceiling):
            chunk = unique[start : start + ceiling]
            result = await self.call("Email/set", destroy=chunk)
            failed = result.get("notDestroyed") or {}
            for message_id in chunk:
                outcome[message_id] = (
                    (failed[message_id] or {}).get("type") or "setError"
                    if message_id in failed
                    else None
                )
        return outcome

    async def identity_id(self, address: str) -> str:
        result, _ = await self._call(
            "Identity/get",
            {"ids": None, "properties": ["id", "email"]},
            submission=True,
        )
        for identity in result["list"]:
            if identity["email"].casefold() == address.casefold():
                return identity["id"]
        raise JMAPError("identityMissing")

    async def submit(
        self,
        message_id: str,
        identity_id: str,
        sent_folder_id: str,
        *,
        from_address: str | None = None,
        hold_for: int | None = None,
        hold_until: str | None = None,
    ) -> dict[str, Any]:
        """Soumet un message ; renvoie la soumission créée (`id`, `sendAt`, `undoStatus`).

        `hold_for`/`hold_until` retiennent la remise côté serveur (T14) : la
        soumission reste `pending` jusqu'à l'échéance et peut être annulée.
        """
        submission: dict[str, Any] = {
            "identityId": identity_id,
            "emailId": message_id,
        }
        envelope = submission_envelope(
            from_address, hold_for=hold_for, hold_until=hold_until
        )
        if envelope is not None:
            submission["envelope"] = envelope
        try:
            result, follow_ups = await self._call(
                "EmailSubmission/set",
                {
                    "create": {"submission": submission},
                    "onSuccessUpdateEmail": {
                        "#submission": {
                            "mailboxIds": {sent_folder_id: True},
                            "keywords/$draft": None,
                            "keywords/$seen": True,
                        },
                    },
                },
                submission=True,
            )
            created = self._set_item(result, "created", "submission")
        except JMAPError as exc:
            if exc.uncertain:
                raise JMAPError("submissionUncertain", uncertain=True) from exc
            raise

        # Une soumission acceptée ne doit pas être rejouée si le rangement échoue.
        for follow_up in follow_ups:
            if isinstance(follow_up, list) and len(follow_up) == 3:
                name, response, _ = follow_up
                if (
                    name == "Email/set"
                    and isinstance(response, dict)
                    and message_id in (response.get("updated") or {})
                ):
                    return created
        logger.warning("Message soumis, rangement dans Envoyés non confirmé")
        return created

    async def submission(self, method: str, **arguments: Any) -> dict[str, Any]:
        """Appel JMAP dans la capacité `submission` (`EmailSubmission/*`)."""
        result, _ = await self._call(method, arguments, submission=True)
        return result

    async def pending_submissions(self, limit: int = 200) -> list[dict[str, Any]]:
        """Soumissions encore **en attente** (`undoStatus: pending`) — envois retenus.

        `EmailSubmission/query` ne trie pas par `sendAt` (`unsupportedSort`) : la
        liste est rendue telle quelle et triée par l'appelant.
        """
        query = await self.submission(
            "EmailSubmission/query", filter={"undoStatus": "pending"}, limit=limit
        )
        ids = [item for item in (query.get("ids") or []) if isinstance(item, str)]
        if not ids:
            return []
        result = await self.submission(
            "EmailSubmission/get", ids=ids, properties=SUBMISSION_PROPERTIES
        )
        return [item for item in (result.get("list") or []) if isinstance(item, dict)]

    async def cancel_submission(self, submission_id: str) -> dict[str, Any]:
        """Annule une remise encore en attente ; `cannotUnsend` si elle est partie."""
        result = await self.submission(
            "EmailSubmission/set", update={submission_id: {"undoStatus": "canceled"}}
        )
        return self._set_item(result, "updated", submission_id)

    async def upload(
        self, content: AsyncIterable[bytes], media_type: str, size: int | None
    ) -> dict[str, Any]:
        session = await self.session()
        account_id = session["primaryAccounts"][MAIL]
        maximum = session["capabilities"][CORE].get("maxSizeUpload")
        if size is not None and type(maximum) is int and size > maximum:
            raise JMAPError("tooLarge")

        headers = {"Content-Type": media_type}
        if size is not None:
            headers["Content-Length"] = str(size)
        response = await self._request(
            "POST",
            self._url(session["uploadUrl"], accountId=account_id),
            content=content,
            headers=headers,
        )
        result = self._json(response)
        blob_id = result.get("blobId")
        if (
            result.get("accountId") != account_id
            or not isinstance(blob_id, str)
            or not JMAP_ID.fullmatch(blob_id)
            or type(result.get("size")) is not int
            or result["size"] < 0
        ):
            raise JMAPError("invalidResponse")
        return result

    async def download(self, blob_id: str, name: str) -> httpx.Response:
        session = await self.session()
        url = self._url(
            session["downloadUrl"],
            accountId=session["primaryAccounts"][MAIL],
            blobId=blob_id,
            name=name,
            type="application/octet-stream",
        )
        return await self._request(
            "GET", url, stream=True, headers={"Accept-Encoding": "identity"}
        )

    # --- Règles de classement (T17) : scripts Sieve (RFC 9661) ---------------- #

    async def sieve_scripts(self) -> list[dict[str, Any]]:
        """Scripts Sieve de la boîte (`SieveScript/get`)."""
        result, _ = await self._call(
            "SieveScript/get",
            {"ids": None, "properties": SIEVE_PROPERTIES},
            sieve=True,
        )
        return [
            item for item in (result.get("list") or []) if isinstance(item, dict)
        ]

    async def sieve_script_content(self, blob_id: str) -> str:
        """Texte d'un script Sieve (téléchargement du blob `application/sieve`)."""
        response = await self.download(blob_id, "script.sieve")
        try:
            return (await response.aread()).decode("utf-8", "replace")
        finally:
            await response.aclose()

    async def _upload_sieve(self, text: str) -> str:
        data = text.encode("utf-8")

        async def chunks():
            yield data

        blob = await self.upload(chunks(), "application/sieve", len(data))
        return blob["blobId"]

    async def create_sieve_script(self, name: str, text: str) -> dict[str, Any]:
        """Crée et **active** un script Sieve à partir de son texte."""
        blob_id = await self._upload_sieve(text)
        result, _ = await self._call(
            "SieveScript/set",
            {
                "create": {
                    "script": {"name": name, "blobId": blob_id, "isActive": True}
                }
            },
            sieve=True,
        )
        return self._set_item(result, "created", "script")

    async def update_sieve_script(
        self, script_id: str, text: str, *, name: str | None = None
    ) -> None:
        """Remplace le contenu d'un script existant et le laisse **actif**."""
        blob_id = await self._upload_sieve(text)
        patch: dict[str, Any] = {"blobId": blob_id, "isActive": True}
        if name is not None:
            patch["name"] = name
        result, _ = await self._call(
            "SieveScript/set", {"update": {script_id: patch}}, sieve=True
        )
        self._set_item(result, "updated", script_id)

    async def delete_sieve_script(self, script_id: str) -> None:
        """Désactive puis détruit un script (Stalwart refuse de détruire un actif)."""
        try:
            await self._call(
                "SieveScript/set",
                {"update": {script_id: {"isActive": False}}},
                sieve=True,
            )
        except JMAPError as exc:
            if exc.kind != "notFound":
                logger.warning("Désactivation du script Sieve différée (%s)", exc.kind)
        result, _ = await self._call(
            "SieveScript/set", {"destroy": [script_id]}, sieve=True
        )
        failed = (result.get("notDestroyed") or {}).get(script_id)
        if failed is not None:
            raise JMAPError(failed.get("type") or "setError")

    # --- Répondeur d'absence (T17) : singleton `VacationResponse` (RFC 9073) --- #

    async def vacation_response(self) -> dict[str, Any]:
        """Répondeur d'absence de la boîte (singleton `VacationResponse`)."""
        result, _ = await self._call(
            "VacationResponse/get",
            {"ids": None, "properties": VACATION_PROPERTIES},
            vacation=True,
        )
        items = [
            item for item in (result.get("list") or []) if isinstance(item, dict)
        ]
        if not items:
            raise JMAPError("invalidResponse", uncertain=True)
        return items[0]

    async def set_vacation_response(self, values: dict[str, Any]) -> None:
        """Met à jour le singleton : activation/désactivation, bornes et message.

        `values` porte `isEnabled`/`fromDate`/`toDate`/`subject`/`textBody`/
        `htmlBody`. Le garde-fou anti-boucle est **assuré par Stalwart** : il ne
        répond jamais à un message portant `Auto-Submitted: auto-replied`
        (RFC 3834), donc deux répondeurs ne peuvent pas s'entre-répondre.
        """
        result, _ = await self._call(
            "VacationResponse/set",
            {"update": {"singleton": values}},
            vacation=True,
        )
        self._set_item(result, "updated", "singleton")

    # --- Synchronisation (T18) : états JMAP, rattrapage et push ------------- #

    async def _state(self, type_name: str) -> str:
        """État courant d'un type (`Foo/get` à liste vide : aucun objet chargé)."""
        result, _ = await self._call(
            f"{type_name}/get",
            {"ids": []},
            submission=type_name == "EmailSubmission",
        )
        state = result.get("state")
        if not isinstance(state, str) or not state:
            raise JMAPError("invalidResponse", uncertain=True)
        return state

    async def states(self) -> dict[str, str]:
        """États JMAP courants des types suivis : point de départ du rattrapage."""
        return {name: await self._state(name) for name in SYNC_TYPES}

    async def changes(self, since: Mapping[str, str]) -> dict[str, Any]:
        """Rattrapage par états : interroge `Foo/changes` pour chaque type suivi.

        Renvoie `states` (nouveaux états à mémoriser par le client), `changed`
        (types ayant bougé depuis `since`) et `resync` (types dont l'état est trop
        ancien — `cannotCalculateChanges` : le client doit alors recharger la vue
        entière). Un type absent de `since` est simplement **amorcé**, sans
        changement signalé : le premier appel n'entraîne aucun rafraîchissement.
        """
        states: dict[str, str] = {}
        changed: dict[str, bool] = {}
        resync: list[str] = []
        for name in SYNC_TYPES:
            old = since.get(name)
            if not isinstance(old, str) or not old:
                states[name] = await self._state(name)
                changed[name] = False
                continue
            try:
                result, _ = await self._call(
                    f"{name}/changes",
                    {"sinceState": old},
                    submission=name == "EmailSubmission",
                )
            except JMAPError as exc:
                if exc.kind != "cannotCalculateChanges":
                    raise
                resync.append(name)
                states[name] = await self._state(name)
                changed[name] = True
                continue
            new_state = result.get("newState")
            if not isinstance(new_state, str) or not new_state:
                raise JMAPError("invalidResponse", uncertain=True)
            states[name] = new_state
            changed[name] = bool(
                result.get("created")
                or result.get("updated")
                or result.get("destroyed")
                or result.get("hasMoreChanges")
            )
        return {"states": states, "changed": changed, "resync": resync}

    async def event_source_url(self, types: list[str], *, ping: int = 10) -> str:
        """URL du flux d'événements du serveur (`eventSourceUrl`, RFC 8620 §7.3)."""
        session = await self.session()
        template = session.get("eventSourceUrl")
        if not isinstance(template, str) or not template:
            raise JMAPError("pushUnavailable")
        return self._url(
            template, types=",".join(types), closeafter="no", ping=str(ping)
        )

    async def stream_events(self, url: str) -> AsyncIterable[tuple[str, str]]:
        """Flux d'événements SSE depuis `url` : rend `(event, data)` au fil de l'eau.

        `url` provient de `event_source_url` (vérifiée en amont : une boîte sans
        `eventSourceUrl` échoue avant l'ouverture du flux). `event` vaut `state`
        (changement d'état), `ping` (battement de maintien) ou `close`. Le flux HTTP
        est **refermé** dès que l'appelant quitte le générateur.
        """
        response = await self._request(
            "GET", url, stream=True, headers={"Accept": "text/event-stream"}
        )
        try:
            event: str | None = None
            data: list[str] = []
            async for raw in response.aiter_lines():
                line = raw.rstrip("\r")
                if not line:
                    if data:
                        yield event or "message", "\n".join(data)
                    event, data = None, []
                    continue
                if line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event = value
                elif field == "data":
                    data.append(value)
        finally:
            await response.aclose()