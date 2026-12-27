"""Tests — administration Stalwart : **confirmation** des opérations JMAP.

Un HTTP 200 ne prouve **pas** qu'une opération a réussi : Stalwart renvoie le
refus **dans** la réponse (`notCreated`/`notUpdated`/`notDestroyed`). Ces tests
vérifient que le client :

* rejette un `notDestroyed`/`notUpdated`/`notCreated` (le refus est **certain**) ;
* traite un compte **déjà absent** comme une absence fiable (place libérable) ;
* marque `uncertain` une suppression **exécutée dont la réponse s'est perdue**, et
  une destruction **non confirmée** par la relecture — l'appelant conserve alors
  une réservation **reprenable** ;
* refuse de modifier un compte qu'il ne peut pas prouver gérer (`AccountConflict`).

Aucun serveur réel : le transport JMAP est simulé (`httpx.MockTransport`).
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import httpx
import pytest

from app.services.jmap_client import JMAPError
from app.services.stalwart_admin import STALWART, AccountConflict, StalwartAdmin

SESSION_URL = "http://stalwart:8080/jmap/session"
ADDRESS = "contact@hotel.localhost"

SESSION = {
    "capabilities": {
        "urn:ietf:params:jmap:core": {"maxObjectsInGet": 500},
        "urn:ietf:params:jmap:mail": {},
    },
    "primaryAccounts": {
        "urn:ietf:params:jmap:mail": "a",
        STALWART: "a",
    },
    "apiUrl": "http://stalwart:8080/jmap/",
    "uploadUrl": "http://stalwart:8080/jmap/upload/{accountId}/",
    "downloadUrl": "http://stalwart:8080/jmap/download/{accountId}/{blobId}/{name}?accept={type}",
}


class FakeStalwart:
    """Serveur d'administration Stalwart simulé : comptes, domaines, pannes.

    Les drapeaux reproduisent les réponses ambiguës d'un vrai serveur :
    `refuse_*` (refus **dans** un HTTP 200), `destroy_is_ineffective` (le serveur
    répond mais le compte est toujours là), `expire_after_destroy` (destruction
    exécutée puis réponse perdue), `fail_with` (panne de transport).
    """

    def __init__(self, accounts=None, *, domain_names=None):
        self.accounts: dict[str, str] = dict(accounts or {})
        self.domain_names: dict[str, str] = dict(domain_names or {})
        self.domains: dict[str, dict] = {
            name: {"id": did, "name": name} for did, name in self.domain_names.items()
        }
        self.calls: list[str] = []
        self.updates: list[tuple[str, dict]] = []
        self.fail_with: Exception | None = None
        self.refuse_create = False
        self.refuse_update = False
        self.refuse_destroy = False
        self.destroy_is_ineffective = False
        self.expire_after_destroy = False
        # Course d'unicité : l'adresse apparaît côté serveur **entre** la lecture et
        # la création ; Stalwart refuse alors la création (`primaryKeyViolation`).
        self.race_create = False
        self._seq = 0

    # --- Serveur ----------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=dict(SESSION))
        if self.fail_with is not None:
            raise self.fail_with
        body = json.loads(request.content or b"{}")
        method, arguments, call_id = body["methodCalls"][0]
        self.calls.append(method)
        result = self._dispatch(method, arguments)
        return httpx.Response(200, json={"methodResponses": [[method, result, call_id]]})

    def _dispatch(self, method: str, arguments: dict) -> dict:
        namespace, _, verb = method.partition("/")
        type_name = namespace.split(":", 1)[1]
        if verb == "query":
            return {"accountId": "a", "ids": self._ids(type_name)}
        if verb == "get":
            return {"accountId": "a", "list": self._items(type_name), "state": "s"}
        if verb == "set":
            return self._apply_set(type_name, arguments)
        raise AssertionError(method)

    def _ids(self, type_name: str) -> list[str]:
        if type_name == "Account":
            return list(self.accounts)
        return list(self.domains)

    def _items(self, type_name: str) -> list[dict]:
        if type_name == "Account":
            return [{"id": i, "emailAddress": a} for i, a in self.accounts.items()]
        return list(self.domains.values())

    def _apply_set(self, type_name: str, arguments: dict) -> dict:
        result: dict = {"accountId": "a"}
        create = arguments.get("create") or {}
        update = arguments.get("update") or {}
        destroy = arguments.get("destroy") or []

        if create:
            created, refused = {}, {}
            for key, fields in create.items():
                if self.race_create and type_name == "Account":
                    # Un autre acteur vient de créer la même adresse : Stalwart
                    # refuse notre création (contrainte d'unicité) et le compte
                    # existe désormais côté serveur.
                    self.accounts["racer"] = ADDRESS
                    refused[key] = {"type": "primaryKeyViolation"}
                    continue
                if self.refuse_create:
                    refused[key] = {"type": "forbidden"}
                    continue
                self._seq += 1
                new_id = f"n{self._seq}"
                if type_name == "Account":
                    domain = self.domain_names.get(fields.get("domainId"), "localhost")
                    self.accounts[new_id] = f"{fields.get('name')}@{domain}"
                else:
                    name = fields.get("name")
                    self.domains[name] = {"id": new_id, "name": name}
                    self.domain_names[new_id] = name
                created[key] = {"id": new_id}
            if created:
                result["created"] = created
            if refused:
                result["notCreated"] = refused

        if update:
            updated, refused = {}, {}
            for obj_id, patch in update.items():
                if self.refuse_update:
                    refused[obj_id] = {"type": "invalidProperties"}
                    continue
                self.updates.append((obj_id, dict(patch)))
                updated[obj_id] = None
            if updated:
                result["updated"] = updated
            if refused:
                result["notUpdated"] = refused

        if destroy:
            destroyed, refused = {}, {}
            for obj_id in destroy:
                if self.refuse_destroy:
                    refused[obj_id] = {"type": "forbidden"}
                    continue
                if not self.destroy_is_ineffective:
                    self.accounts.pop(obj_id, None)
                destroyed[obj_id] = None
            if destroyed:
                result["destroyed"] = destroyed
            if refused:
                result["notDestroyed"] = refused
            if self.expire_after_destroy:
                raise httpx.ConnectError("réponse perdue")
        return result


@contextlib.asynccontextmanager
async def admin_for(fake: FakeStalwart):
    transport = httpx.MockTransport(fake.handler)
    async with httpx.AsyncClient(transport=transport) as http:
        yield StalwartAdmin(http, "admin", "secret", SESSION_URL)


# --- Suppression : confirmation de la destruction --------------------------

def test_remove_account_reports_not_destroyed():
    """`notDestroyed` (HTTP 200) : la destruction est **refusée**, le compte reste intact."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.refuse_destroy = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.remove_account(ADDRESS, expected_id="a1")
        assert exc.value.kind == "notDestroyed:forbidden"
        assert exc.value.uncertain is False  # le serveur a répondu : refus certain
        assert fake.accounts == {"a1": ADDRESS}

    asyncio.run(scenario())


def test_remove_account_succeeds_when_already_absent():
    """Compte **déjà absent** : absence fiable ⇒ la place peut être libérée."""
    async def scenario():
        fake = FakeStalwart({})
        async with admin_for(fake) as admin:
            assert await admin.remove_account(ADDRESS) is True
        # Aucun `Account/set` n'est nécessaire : rien à détruire.
        assert "x:Account/set" not in fake.calls

    asyncio.run(scenario())


def test_remove_account_expired_destroy_response_is_uncertain():
    """Destruction **exécutée** côté serveur mais réponse perdue ⇒ `uncertain`."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.expire_after_destroy = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.remove_account(ADDRESS, expected_id="a1")
        assert exc.value.uncertain is True  # l'appelant garde la réservation
        assert ADDRESS not in fake.accounts.values()  # la destruction a bien eu lieu

    asyncio.run(scenario())


def test_remove_account_unconfirmed_keeps_the_account():
    """Le serveur répond mais la relecture montre le compte : destruction non confirmée."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.destroy_is_ineffective = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.remove_account(ADDRESS, expected_id="a1")
        assert exc.value.kind == "destroyUnconfirmed"
        assert exc.value.uncertain is True
        assert fake.accounts == {"a1": ADDRESS}

    asyncio.run(scenario())


def test_remove_account_refuses_a_foreign_account():
    """Compte non maîtrisé : `AccountConflict`, aucune destruction."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            with pytest.raises(AccountConflict):
                await admin.remove_account(ADDRESS, expected_id="autre")
        assert fake.accounts == {"a1": ADDRESS}
        assert "x:Account/set" not in fake.calls

    asyncio.run(scenario())


# --- Écriture du secret : confirmation de la mise à jour -------------------

def test_set_password_reports_not_updated():
    """`notUpdated` (HTTP 200) : la mise à jour est **refusée**."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.refuse_update = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.set_password("a1", "nouveau")
        assert exc.value.kind == "notUpdated:invalidProperties"
        assert exc.value.uncertain is False

    asyncio.run(scenario())


def test_suspend_account_revokes_the_secret():
    """Suspension = révocation du secret (Stalwart 1.2.4 n'a pas de compte « désactivé »)."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            assert await admin.suspend_account(ADDRESS, expected_id="a1") is True
        (obj_id, patch), = fake.updates
        assert obj_id == "a1"
        assert "credentials/0/secret" in patch

    asyncio.run(scenario())


def test_suspend_account_absent_returns_false():
    async def scenario():
        fake = FakeStalwart({})
        async with admin_for(fake) as admin:
            assert await admin.suspend_account(ADDRESS, expected_id="a1") is False
        assert fake.updates == []

    asyncio.run(scenario())


# --- Création : confirmation de la création --------------------------------

def test_ensure_account_reports_not_created():
    """`notCreated` (HTTP 200) : la création est **refusée**, pas de compte fantôme."""
    async def scenario():
        fake = FakeStalwart({})
        fake.refuse_create = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.ensure_account(ADDRESS, "secret")
        assert exc.value.kind == "notCreated:forbidden"
        assert fake.accounts == {}

    asyncio.run(scenario())


def test_ensure_account_conflicts_with_a_foreign_account():
    """Adresse déjà présente sans preuve de propriété : `AccountConflict`, rien modifié."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            with pytest.raises(AccountConflict):
                await admin.ensure_account(ADDRESS, "secret", expected_id=None)
        assert fake.accounts == {"a1": ADDRESS}
        assert fake.updates == []  # aucun secret réécrit sur le compte tiers

    asyncio.run(scenario())


def test_ensure_account_reports_a_lost_uniqueness_race_as_a_conflict():
    """Course d'unicité : l'adresse apparaît entre la lecture et la création ⇒ conflit.

    Stalwart refuse alors la création (`notCreated:primaryKeyViolation`). Le client
    relit et, faute de preuve de propriété, répond un **conflit** — jamais un échec
    ambigu (`502`) qui laisserait croire à une panne.
    """
    async def scenario():
        fake = FakeStalwart({})
        fake.race_create = True
        async with admin_for(fake) as admin:
            with pytest.raises(AccountConflict):
                await admin.ensure_account(ADDRESS, "secret", expected_id=None)
        assert fake.accounts == {"racer": ADDRESS}  # le compte concurrent n'est pas touché

    asyncio.run(scenario())
