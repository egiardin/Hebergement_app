"""Tests — client JMAP : réécriture de l'origine des endpoints de session.

Stalwart annonce son `apiUrl` sur son URL publique (`STALWART_PUBLIC_URL`), qui
n'est pas joignable depuis le conteneur api. Le client doit réécrire cette
origine vers celle, joignable, de `session_url` (sauf surcharge explicite).
"""
import asyncio

import httpx
import pytest

from app.services.jmap_client import JMAPClient, JMAPError

INTERNAL_SESSION_URL = "http://stalwart:8080/jmap/session"

# Session renvoyée par Stalwart : endpoints sur l'origine publique injoignable.
SESSION = {
    "capabilities": {
        "urn:ietf:params:jmap:core": {"maxObjectsInGet": 500, "maxSizeUpload": 50000000},
        "urn:ietf:params:jmap:mail": {},
    },
    "primaryAccounts": {"urn:ietf:params:jmap:mail": "c"},
    "apiUrl": "https://localhost:8443/jmap/",
    "uploadUrl": "https://localhost:8443/jmap/upload/{accountId}/",
    "downloadUrl": "https://localhost:8443/jmap/download/{accountId}/{blobId}/{name}?accept={type}",
}


def test_default_origin_is_derived_from_session_url():
    async def scenario():
        async with httpx.AsyncClient() as http:
            client = JMAPClient(http, "u", "p", INTERNAL_SESSION_URL)
            assert client.endpoint_origin == "http://stalwart:8080"
            assert client._url(SESSION["apiUrl"]) == "http://stalwart:8080/jmap/"
            assert (
                client._url(SESSION["uploadUrl"], accountId="c")
                == "http://stalwart:8080/jmap/upload/c/"
            )

    asyncio.run(scenario())


def test_explicit_origin_override_is_respected():
    async def scenario():
        async with httpx.AsyncClient() as http:
            client = JMAPClient(
                http, "u", "p", INTERNAL_SESSION_URL, endpoint_origin="http://proxy:9000"
            )
            assert client._url(SESSION["apiUrl"]) == "http://proxy:9000/jmap/"

    asyncio.run(scenario())


def test_folders_posts_to_reachable_internal_origin():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.method == "GET":
            return httpx.Response(200, json=SESSION)
        return httpx.Response(
            200,
            json={
                "methodResponses": [
                    [
                        "Mailbox/get",
                        {
                            "accountId": "c",
                            "list": [
                                {
                                    "id": "mb1",
                                    "name": "Boîte de réception",
                                    "role": "inbox",
                                    "unreadEmails": 2,
                                    "totalEmails": 5,
                                }
                            ],
                        },
                        "0",
                    ]
                ]
            },
        )

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            client = JMAPClient(http, "u", "p", INTERNAL_SESSION_URL)
            return await client.folders()

    folders = asyncio.run(scenario())
    assert folders[0]["name"] == "Boîte de réception"
    assert seen == ["http://stalwart:8080/jmap/session", "http://stalwart:8080/jmap/"]


def test_transport_error_becomes_unavailable_uncertain():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("réseau indisponible", request=request)

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            client = JMAPClient(http, "u", "p", INTERNAL_SESSION_URL)
            with pytest.raises(JMAPError) as info:
                await client.folders()
            return info.value

    error = asyncio.run(scenario())
    assert error.kind == "unavailable"
    assert error.uncertain is True


def test_http_status_is_mapped_to_error_kind():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=SESSION)
        return httpx.Response(401)

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            client = JMAPClient(http, "u", "p", INTERNAL_SESSION_URL)
            with pytest.raises(JMAPError) as info:
                await client.folders()
            return info.value

    error = asyncio.run(scenario())
    assert error.kind == "authentication"
    assert error.uncertain is False
