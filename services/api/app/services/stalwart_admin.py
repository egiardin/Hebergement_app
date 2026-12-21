"""Administration Stalwart via la capability `urn:stalwart:jmap`.

Ce client sert au provisionnement par script des domaines et comptes de messagerie :
jeu de données de test (T02) puis, à terme, l'outil `onboard_client` du lot 7. Il
réutilise le transport JMAP de `JMAPClient` et ne parle qu'à l'API de gestion, jamais
au courrier des boîtes.

Authentification : un compte administrateur fourni par l'environnement. En
développement, `docker-compose.yml` expose `STALWART_RECOVERY_ADMIN` (voir la
documentation Stalwart « recovery mode ») ; ce compte de secours donne un accès
complet même en fonctionnement normal et doit être retiré en production.
"""

from __future__ import annotations

from typing import Any

from .jmap_client import CORE, JMAP_ID, JMAPClient, JMAPError

STALWART = "urn:stalwart:jmap"

DOMAIN = "Domain"
ACCOUNT = "Account"
LISTENER = "NetworkListener"

# Relais sortant (soumission + STARTTLS) attendu par l'application. Stalwart ne
# définit par défaut qu'un écouteur `submissions` sur 465 (TLS implicite) : 587
# n'existe pas tant qu'il n'est pas créé explicitement.
SUBMISSION_PORT = 587


class StalwartAdmin(JMAPClient):
    """Accès à l'API de gestion Stalwart, réservé à un compte administrateur."""

    async def session(self) -> dict[str, Any]:
        data = await super().session()
        # Stalwart annonce l'API de gestion dans `primaryAccounts` (`urn:stalwart:jmap`)
        # sans la lister dans `capabilities` : on se fie au compte principal.
        account_id = (data.get("primaryAccounts") or {}).get(STALWART)
        if not isinstance(account_id, str) or not JMAP_ID.fullmatch(account_id):
            raise JMAPError("adminUnavailable")
        return data

    async def admin_call(self, method: str, **arguments: Any) -> dict[str, Any]:
        session = await self.session()
        account_id = session["primaryAccounts"][STALWART]
        payload = {
            "using": [CORE, STALWART],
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
        return result

    async def _objects(self, object_type: str) -> list[dict[str, Any]]:
        query = await self.admin_call(f"x:{object_type}/query", filter={})
        ids = query.get("ids") or []
        if not ids:
            return []
        result = await self.admin_call(f"x:{object_type}/get", ids=ids)
        return result.get("list") or []

    async def domains(self) -> dict[str, dict[str, Any]]:
        return {item["name"]: item for item in await self._objects(DOMAIN)}

    async def accounts(self) -> dict[str, dict[str, Any]]:
        return {
            item["emailAddress"]: item
            for item in await self._objects(ACCOUNT)
            if item.get("emailAddress")
        }

    async def ensure_domain(self, name: str) -> str:
        existing = (await self.domains()).get(name)
        if existing is not None:
            return existing["id"]
        created = await self.admin_call(
            f"x:{DOMAIN}/set", create={"new": {"@type": "Domain", "name": name}}
        )
        return created["created"]["new"]["id"]

    async def ensure_account(
        self,
        address: str,
        password: str,
        *,
        description: str | None = None,
        reset_password: bool = True,
    ) -> str:
        local, separator, domain = address.partition("@")
        if not local or not separator or not domain:
            raise ValueError(f"Adresse de messagerie invalide : {address!r}")

        domain_id = await self.ensure_domain(domain)
        existing = (await self.accounts()).get(address)
        if existing is not None:
            # Le jeu de données exige un mot de passe reproductible : on le réaffirme.
            if reset_password:
                await self.set_password(existing["id"], password)
            return existing["id"]

        fields: dict[str, Any] = {
            "@type": "User",
            "name": local,
            "domainId": domain_id,
            "credentials": {"0": {"@type": "Password", "secret": password}},
        }
        if description:
            fields["description"] = description
        created = await self.admin_call(
            f"x:{ACCOUNT}/set", create={"new": fields}
        )
        return created["created"]["new"]["id"]

    async def set_password(self, account_id: str, password: str) -> None:
        await self.admin_call(
            f"x:{ACCOUNT}/set",
            update={account_id: {"credentials/0/secret": password}},
        )

    async def ensure_submission_listener(self, port: int = SUBMISSION_PORT) -> bool:
        """Garantit un écouteur SMTP de **soumission** (STARTTLS) sur `port`.

        Stalwart n'ouvre par défaut que `submissions` sur 465 (TLS implicite) ; le
        port 587 attendu par le relais sortant de l'application n'existe pas. On
        l'ajoute ici, de façon **idempotente** : rien n'est créé si un écouteur lie
        déjà ce port. Renvoie `True` si un écouteur a été créé.

        Stalwart **lie ses écouteurs au démarrage** : un redémarrage du service est
        nécessaire pour que le port soit réellement ouvert après création.
        """
        bind = f"[::]:{port}"
        for listener in await self._objects(LISTENER):
            if bind in (listener.get("bind") or {}):
                return False
        await self.admin_call(
            f"x:{LISTENER}/set",
            create={
                "new": {
                    "@type": LISTENER,
                    "name": "submission",
                    "bind": {bind: True},
                    "protocol": "smtp",
                    "useTls": True,
                    "implicitTls": False,
                }
            },
        )
        return True

    async def remove_account(self, address: str) -> bool:
        account = (await self.accounts()).get(address)
        if account is None:
            return False
        await self.admin_call(f"x:{ACCOUNT}/set", destroy=[account["id"]])
        return True

    async def remove_domain(self, name: str) -> bool:
        domain = (await self.domains()).get(name)
        if domain is None:
            return False
        await self.admin_call(f"x:{DOMAIN}/set", destroy=[domain["id"]])
        return True
