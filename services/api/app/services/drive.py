"""Lecture d'une photo de signature dans un dossier Google Drive privé.

Le service ne s'authentifie qu'en **lecture** (`drive.readonly`) avec une
**identité de lecture autorisée** sur un dossier dédié. L'appelant lui transmet
un **identifiant Drive** ; le service vérifie que le fichier appartient bien à ce
dossier, qu'il est au format **PNG ou JPEG**, et que sa taille reste **bornée**,
avant de rendre les octets.

Aucune valeur secrète n'est écrite en dur : l'identité de lecture est un **compte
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


class SignaturePhotoError(Exception):
    """Échec de lecture d'une photo de signature.

    `kind` est l'un de : `unavailable` (panne/indisponibilité passagère),
    `notFound` (fichier absent), `forbidden` (hors du dossier autorisé ou refus
    de l'identité de lecture), `unsupported` (format hors PNG/JPEG), `tooLarge`
    (au-delà de la borne), `invalid` (référence mal formée).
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


class DrivePhotoStore:
    """Lecture bornée d'une photo dans un dossier Drive privé dédié."""

    SCOPE = "https://www.googleapis.com/auth/drive.readonly"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    API_BASE = "https://www.googleapis.com/drive/v3"
    ALLOWED = frozenset({"image/png", "image/jpeg"})
    METADATA_FIELDS = "id,name,mimeType,size,trashed,parents"

    def __init__(
        self,
        http: httpx.AsyncClient,
        credentials: dict[str, Any],
        *,
        folder_id: str,
        max_bytes: int,
        token_url: str | None = None,
        api_base: str | None = None,
    ):
        self.http = http
        self.credentials = credentials
        self.folder_id = folder_id
        self.max_bytes = max(int(max_bytes), 1)
        self.token_url = token_url or self.TOKEN_URL
        self.api_base = (api_base or self.API_BASE).rstrip("/")
        self._token: str | None = None
        self._token_expiry = 0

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
        try:
            payload = response.json()
        except ValueError as exc:
            raise SignaturePhotoError("unavailable") from exc
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise SignaturePhotoError("forbidden")
        expires_in = _size(payload.get("expires_in")) or 3600
        self._token = token
        self._token_expiry = now + max(expires_in, 60)
        return token

    async def _get(self, url: str, params: dict[str, str]) -> httpx.Response:
        token = await self._access_token()
        try:
            response = await self.http.get(
                url, params=params, headers={"Authorization": f"Bearer {token}"}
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
        if response.status_code == 429 or response.status_code >= 500:
            raise SignaturePhotoError("unavailable")
        raise SignaturePhotoError("invalid")

    async def _metadata(self, file_id: str) -> dict[str, Any]:
        response = await self._get(
            f"{self.api_base}/files/{file_id}",
            {"fields": self.METADATA_FIELDS, "supportsAllDrives": "true"},
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise SignaturePhotoError("unavailable") from exc
        if not isinstance(data, dict) or data.get("id") != file_id:
            raise SignaturePhotoError("invalid")
        return data

    async def fetch(self, file_id: str) -> SignaturePhoto:
        """Rend la photo (`file_id`) bornée, validée PNG/JPEG et rattachée au dossier."""
        if not isinstance(file_id, str) or not DRIVE_FILE_ID.fullmatch(file_id):
            raise SignaturePhotoError("invalid")
        metadata = await self._metadata(file_id)
        if metadata.get("trashed"):
            raise SignaturePhotoError("notFound")
        mime = metadata.get("mimeType")
        if mime not in self.ALLOWED:
            raise SignaturePhotoError("unsupported")
        if self.folder_id not in (metadata.get("parents") or []):
            raise SignaturePhotoError("forbidden")
        declared = _size(metadata.get("size"))
        if declared is not None and declared > self.max_bytes:
            raise SignaturePhotoError("tooLarge")
        response = await self._get(
            f"{self.api_base}/files/{file_id}",
            {"alt": "media", "supportsAllDrives": "true"},
        )
        content = response.content
        if len(content) > self.max_bytes:
            raise SignaturePhotoError("tooLarge")
        name = metadata.get("name")
        name = name if isinstance(name, str) and name.strip() else "signature"
        return SignaturePhoto(file_id=file_id, name=name, mime_type=mime, data=content)
