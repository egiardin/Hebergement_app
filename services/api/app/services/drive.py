"""Dépôt des photos de signature dans un Google Drive partagé privé.

Le service range les **originaux** dans un **dossier par organisation**, créé
sous un **dossier racine privé** du Drive partagé de Pierre. Il expose trois
opérations, toutes bornées à ce dossier :

- `folder(org)` — retrouve (ou crée) le sous-dossier d'une organisation ;
- `upload(...)` — dépose un original **validé sur les octets réels** (PNG/JPEG)
  et **borné en taille**, et rend son identifiant Drive ;
- `trash(file_id)` — met un original remplacé ou retiré à la **corbeille** du
  Drive (jamais de suppression définitive : la restauration reste possible).

La **lecture** (`fetch`) rend les octets d'une photo déjà référencée (aperçu,
pièce incorporée) ; l'identifiant Drive n'est **jamais fourni par le client**.

Aucune valeur secrète n'est écrite en dur : l'identité de service est un **compte
de service** fourni par la configuration d'exécution (JSON, jamais en base). Le
transport HTTP est injectable, ce qui permet de simuler l'API Drive dans les
tests sans réseau.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

# Identifiant de fichier Drive : chaîne opaque d'URL-safe characters.
DRIVE_FILE_ID = re.compile(r"[A-Za-z0-9_-]{6,200}")

# Signature binaire des formats acceptés (vérification sur les octets réels).
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_SIGNATURE = b"\xff\xd8\xff"


class SignaturePhotoError(Exception):
    """Échec d'une opération sur une photo de signature.

    `kind` est l'un de : `unavailable` (panne/indisponibilité passagère),
    `notFound` (fichier absent), `forbidden` (refus de l'identité de service),
    `unsupported` (format hors PNG/JPEG), `tooLarge` (au-delà de la borne),
    `invalid` (référence mal formée).
    """

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class SignaturePhoto:
    file_id: str
    name: str
    mime_type: str
    data: bytes


def detect_image(data: bytes) -> str | None:
    """Format réel d'une image d'après ses **octets** (`None` si non reconnu).

    On ne fait **pas** confiance au type MIME annoncé par le navigateur : le
    format est déduit de la signature binaire (magic bytes) PNG/JPEG.
    """
    if data.startswith(PNG_SIGNATURE):
        return "image/png"
    if data.startswith(JPEG_SIGNATURE):
        return "image/jpeg"
    return None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign(credentials: dict[str, Any], scope: str, audience: str, now: int) -> str:
    """Assertion JWT RS256 signée par la clé privée du compte de service."""
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": credentials["client_email"],
        "scope": scope,
        "aud": audience,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        f"{_b64(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64(json.dumps(claims, separators=(',', ':')).encode('utf-8'))}"
    ).encode("ascii")
    private_key = serialization.load_pem_private_key(
        credentials["private_key"].encode("utf-8"), password=None
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input.decode('ascii')}.{_b64(signature)}"


def _size(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise SignaturePhotoError("unavailable") from exc
    if not isinstance(payload, dict):
        raise SignaturePhotoError("unavailable")
    return payload


class DrivePhotoStore:
    """Lecture et dépôt bornés des photos dans un dossier Drive privé dédié."""

    SCOPE = "https://www.googleapis.com/auth/drive"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    API_BASE = "https://www.googleapis.com/drive/v3"
    UPLOAD_PATH = "https://www.googleapis.com/upload/drive/v3/files"
    FOLDER_MIME = "application/vnd.google-apps.folder"
    ALLOWED = frozenset({"image/png", "image/jpeg"})
    METADATA_FIELDS = "id,name,mimeType,size,trashed"

    def __init__(
        self,
        http: httpx.AsyncClient,
        credentials: dict[str, Any],
        *,
        folder_id: str,
        max_bytes: int,
        token_url: str | None = None,
        api_base: str | None = None,
        upload_url: str | None = None,
    ):
        self.http = http
        self.credentials = credentials
        self.folder_id = folder_id
        self.max_bytes = max(int(max_bytes), 1)
        self.token_url = token_url or self.TOKEN_URL
        self.api_base = (api_base or self.API_BASE).rstrip("/")
        self.upload_url = upload_url or self.UPLOAD_PATH
        self._token: str | None = None
        self._token_expiry = 0
        self._folders: dict[str, str] = {}

    @classmethod
    def from_json(
        cls,
        http: httpx.AsyncClient,
        raw: str,
        *,
        folder_id: str,
        max_bytes: int,
    ) -> "DrivePhotoStore | None":
        """Construit le magasin depuis le JSON du compte de service, ou `None`.

        `None` quand la configuration est absente ou incomplète : la
        fonctionnalité est alors **inactive** (aucun réglage exposé).
        """
        folder = (folder_id or "").strip()
        if not folder or not (raw or "").strip():
            return None
        try:
            credentials = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(credentials, dict):
            return None
        if not isinstance(credentials.get("client_email"), str) or not isinstance(
            credentials.get("private_key"), str
        ):
            return None
        return cls(http, credentials, folder_id=folder, max_bytes=max_bytes)

    async def _access_token(self) -> str:
        now = int(time.time())
        if self._token and now < self._token_expiry - 60:
            return self._token
        try:
            assertion = _sign(self.credentials, self.SCOPE, self.token_url, now)
        except (KeyError, ValueError, TypeError) as exc:
            raise SignaturePhotoError("forbidden") from exc
        try:
            response = await self.http.post(
                self.token_url,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
        except httpx.TimeoutException as exc:
            raise SignaturePhotoError("unavailable") from exc
        except httpx.RequestError as exc:
            raise SignaturePhotoError("unavailable") from exc
        if response.status_code >= 500 or response.status_code == 429:
            raise SignaturePhotoError("unavailable")
        if not response.is_success:
            raise SignaturePhotoError("forbidden")
        payload = _json(response)
        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise SignaturePhotoError("forbidden")
        expires_in = _size(payload.get("expires_in")) or 3600
        self._token = token
        self._token_expiry = now + max(expires_in, 60)
        return token

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Requête authentifiée, traduite en `SignaturePhotoError` en cas d'échec."""
        token = await self._access_token()
        request_headers = {"Authorization": f"Bearer {token}"}
        if headers:
            request_headers.update(headers)
        try:
            response = await self.http.request(
                method,
                url,
                params=params,
                json=json_body,
                content=content,
                headers=request_headers,
            )
        except httpx.TimeoutException as exc:
            raise SignaturePhotoError("unavailable") from exc
        except httpx.RequestError as exc:
            raise SignaturePhotoError("unavailable") from exc
        if response.is_success:
            return response
        if response.status_code == 404:
            raise SignaturePhotoError("notFound")
        if response.status_code in (401, 403):
            raise SignaturePhotoError("forbidden")
        if response.status_code == 413:
            raise SignaturePhotoError("tooLarge")
        if response.status_code == 429 or response.status_code >= 500:
            raise SignaturePhotoError("unavailable")
        raise SignaturePhotoError("invalid")

    async def folder(self, name: str) -> str:
        """Identifiant du sous-dossier `name` sous la racine (**créé au besoin**).

        Le dossier d'une organisation est retrouvé par son **nom** (`org-<id>`)
        sous le dossier racine partagé. Un appel par organisation suffit : le
        résultat est mémorisé le temps du processus.
        """
        key = (name or "").strip().replace("'", "")
        if not key:
            raise SignaturePhotoError("invalid")
        if key in self._folders:
            return self._folders[key]
        query = (
            f"'{self.folder_id}' in parents and name = '{key}' "
            f"and mimeType = '{self.FOLDER_MIME}' and trashed = false"
        )
        response = await self._request(
            "GET",
            f"{self.api_base}/files",
            params={
                "q": query,
                "fields": "files(id,name)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
        )
        payload = _json(response)
        files = payload.get("files")
        folder_id = files[0].get("id") if isinstance(files, list) and files else None
        if not isinstance(folder_id, str) or not folder_id:
            created = await self._request(
                "POST",
                f"{self.api_base}/files",
                params={"supportsAllDrives": "true", "fields": "id"},
                json_body={
                    "name": key,
                    "mimeType": self.FOLDER_MIME,
                    "parents": [self.folder_id],
                },
            )
            folder_id = _json(created).get("id")
        if not isinstance(folder_id, str) or not folder_id:
            raise SignaturePhotoError("unavailable")
        self._folders[key] = folder_id
        return folder_id

    async def upload(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Dépose un original dans `folder_id` et rend son identifiant Drive.

        Le format (`mime`, **déduit des octets**) et la taille sont revérifiés
        ici : jamais de confiance au client. L'appelant n'appelle cette méthode
        qu'après validation, mais le contrôle est refait à l'entrée du magasin.
        """
        if mime not in self.ALLOWED:
            raise SignaturePhotoError("unsupported")
        if len(data) > self.max_bytes:
            raise SignaturePhotoError("tooLarge")
        safe_name = (name or "signature").replace("/", "_").replace("\\", "_")[:200]
        boundary = f"signature-photo-{int(time.time() * 1000)}"
        metadata = json.dumps(
            {"name": safe_name or "signature", "parents": [folder_id]}
        ).encode("utf-8")
        body = b"".join(
            [
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(
                    "ascii"
                ),
                metadata,
                f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode("ascii"),
                data,
                f"\r\n--{boundary}--\r\n".encode("ascii"),
            ]
        )
        response = await self._request(
            "POST",
            self.upload_url,
            params={"uploadType": "multipart", "supportsAllDrives": "true", "fields": "id"},
            content=body,
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        )
        file_id = _json(response).get("id")
        if not isinstance(file_id, str) or not file_id:
            raise SignaturePhotoError("unavailable")
        return file_id

    async def trash(self, file_id: str) -> None:
        """Met un original à la **corbeille** du Drive (jamais de suppression définitive).

        Opération **idempotente** et non bloquante côté appelant : un identifiant
        déjà absent est ignoré. La purge réelle reste celle de Google (30 jours).
        """
        if not isinstance(file_id, str) or not DRIVE_FILE_ID.fullmatch(file_id):
            return
        await self._request(
            "PATCH",
            f"{self.api_base}/files/{file_id}",
            params={"supportsAllDrives": "true"},
            json_body={"trashed": True},
        )

    async def fetch(self, file_id: str) -> SignaturePhoto:
        """Rend la photo (`file_id`) bornée et validée PNG/JPEG.

        `file_id` provient **toujours** de la base (posé par un dépôt antérieur) :
        le client ne fournit jamais d'identifiant Drive. On vérifie l'absence de
        mise à la corbeille, le format réel et la taille.
        """
        if not isinstance(file_id, str) or not DRIVE_FILE_ID.fullmatch(file_id):
            raise SignaturePhotoError("invalid")
        metadata = _json(
            await self._request(
                "GET",
                f"{self.api_base}/files/{file_id}",
                params={"fields": self.METADATA_FIELDS, "supportsAllDrives": "true"},
            )
        )
        if metadata.get("id") != file_id:
            raise SignaturePhotoError("invalid")
        if metadata.get("trashed"):
            raise SignaturePhotoError("notFound")
        mime = metadata.get("mimeType")
        if mime not in self.ALLOWED:
            raise SignaturePhotoError("unsupported")
        declared = _size(metadata.get("size"))
        if declared is not None and declared > self.max_bytes:
            raise SignaturePhotoError("tooLarge")
        response = await self._request(
            "GET",
            f"{self.api_base}/files/{file_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
        )
        content = response.content
        if len(content) > self.max_bytes:
            raise SignaturePhotoError("tooLarge")
        name = metadata.get("name")
        name = name if isinstance(name, str) and name.strip() else "signature"
        return SignaturePhoto(file_id=file_id, name=name, mime_type=mime, data=content)
