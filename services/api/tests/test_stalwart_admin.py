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
import base64
import contextlib
import json

import httpx
import pytest

from app.services.jmap_client import MAIL, JMAPError
from app.services.stalwart_admin import (
    STALWART,
    SUSPENDED_PERMISSIONS,
    AccountConflict,
    StalwartAdmin,
)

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
        # Champs par compte (dont `permissions`) : la suspension les écrit, la
        # réactivation les relit — on les modélise pour vérifier la **préservation**.
        self.fields: dict[str, dict] = {}
        # Secret par **adresse** : c'est lui qui prouve la propriété d'un compte
        # (`identify_account` ouvre une session avec le secret prévu).
        self.passwords: dict[str, str] = {}
        self.admin_principal = "admin"
        self.fail_with: Exception | None = None
        self.refuse_create = False
        self.refuse_update = False
        self.refuse_destroy = False
        self.destroy_is_ineffective = False
        self.expire_after_destroy = False
        # Réponse **ambiguë** : le serveur applique la modification mais omet la
        # confirmation (`updated`). L'appelant doit rester en état reprenable.
        self.silent_update = False
        # Course d'unicité : l'adresse apparaît côté serveur **entre** la lecture et
        # la création ; Stalwart refuse alors la création (`primaryKeyViolation`).
        self.race_create = False
        self._seq = 0

    # --- Serveur ----------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return self._session(request)
        if self.fail_with is not None:
            raise self.fail_with
        body = json.loads(request.content or b"{}")
        method, arguments, call_id = body["methodCalls"][0]
        self.calls.append(method)
        result = self._dispatch(method, arguments)
        return httpx.Response(200, json={"methodResponses": [[method, result, call_id]]})

    def _session(self, request: httpx.Request) -> httpx.Response:
        """Session JMAP **selon les identifiants** : admin, ou compte prouvé par son secret.

        Reproduit la **preuve par le secret** : une adresse **seule** n'ouvre pas de
        session ; il faut le mot de passe **prévu** pour ce compte.
        """
        principal, password = self._credentials(request)
        if principal == self.admin_principal:
            return httpx.Response(200, json=dict(SESSION))
        account_id = self._account_id_for(principal)
        if account_id is not None and self.passwords.get(principal) == password:
            return httpx.Response(
                200,
                json={
                    "capabilities": dict(SESSION["capabilities"]),
                    "primaryAccounts": {MAIL: account_id, STALWART: account_id},
                    "apiUrl": SESSION["apiUrl"],
                    "uploadUrl": SESSION["uploadUrl"],
                    "downloadUrl": SESSION["downloadUrl"],
                },
            )
        return httpx.Response(401, json={"error": "unauthorized"})

    @staticmethod
    def _credentials(request: httpx.Request) -> tuple[str, str]:
        header = request.headers.get("Authorization", "")
        if not header.lower().startswith("basic "):
            return "", ""
        try:
            raw = base64.b64decode(header.split(" ", 1)[1]).decode("utf-8")
        except Exception:
            return "", ""
        principal, _, password = raw.partition(":")
        return principal, password

    def _account_id_for(self, address: str) -> str | None:
        for obj_id, value in self.accounts.items():
            if value == address:
                return obj_id
        return None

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
            return [
                {"id": i, "emailAddress": a, **self.fields.get(i, {})}
                for i, a in self.accounts.items()
            ]
        return list(self.domains.values())

    def _apply_patch(self, obj_id: str, patch: dict) -> None:
        """Applique un patch JMAP `update` : clés pointées (`a/b/c`) ou blocs entiers.

        Une valeur `None` **supprime** la clé visée (levée d'une permission par
        chemin). Modélise la sémantique de Stalwart pour vérifier la préservation
        des permissions d'un compte.
        """
        fields = self.fields.setdefault(obj_id, {})
        for path, value in patch.items():
            cursor = fields
            parts = path.split("/")
            for part in parts[:-1]:
                nxt = cursor.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    cursor[part] = nxt
                cursor = nxt
            last = parts[-1]
            if value is None:
                cursor.pop(last, None)
            else:
                cursor[last] = value
        # Le secret posé par `set_password` devient le secret **attendu** du compte.
        address = self.accounts.get(obj_id)
        secret = (fields.get("credentials") or {}).get("0", {}).get("secret")
        if address is not None and secret is not None:
            self.passwords[address] = secret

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
                    address = f"{fields.get('name')}@{domain}"
                    self.accounts[new_id] = address
                    secret = (fields.get("credentials") or {}).get("0", {}).get("secret")
                    if secret is not None:
                        self.passwords[address] = secret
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
                self._apply_patch(obj_id, patch)
                updated[obj_id] = None
            # Réponse **ambiguë** : la modification a été appliquée mais la
            # confirmation (`updated`) est omise — l'appelant ne peut pas la tenir
            # pour acquise.
            if updated and not self.silent_update:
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


def test_set_password_confirmed_by_a_null_entry_is_accepted():
    """`updated: {id: null}` **confirme** la modification (RFC 8620 : le `null` vaut succès)."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            assert await admin.set_password("a1", "nouveau") is None
        assert fake.passwords[ADDRESS] == "nouveau"

    asyncio.run(scenario())


def test_set_password_ambiguous_response_is_uncertain():
    """Réponse **vide/ambiguë** (`updated` omis pour l'ID visé) ⇒ `uncertain`.

    Le serveur a répondu un HTTP 200 mais n'a **pas** confirmé l'identifiant visé :
    la modification ne doit **pas** être tenue pour acquise (pas de réussite supposée).
    """
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.silent_update = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.set_password("a1", "nouveau")
        assert exc.value.kind == "updateUnconfirmed"
        assert exc.value.uncertain is True

    asyncio.run(scenario())


# --- Suspension : coupure des **accès** via `permissions` ------------------

def test_suspend_account_disables_access_permissions():
    """Suspension = coupure des **permissions**, jamais du mot de passe.

    Stalwart 1.2.4 n'a pas de « compte désactivé » : on désactive `authenticate`,
    `emailReceive` et `emailSend` via le champ `permissions`. Le secret n'est
    **pas** touché — le changer seul ne couperait ni une session déjà ouverte ni la
    réception SMTP.
    """
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            assert await admin.suspend_account(ADDRESS, expected_id="a1") is True
        (obj_id, patch), = fake.updates
        assert obj_id == "a1"
        disabled = patch["permissions"]["disabledPermissions"]
        assert set(disabled) == set(SUSPENDED_PERMISSIONS)
        assert all(disabled.values())
        assert "credentials/0/secret" not in patch  # mot de passe jamais modifié
        assert fake.fields["a1"]["permissions"]["@type"] == "Merge"

    asyncio.run(scenario())


def test_suspend_account_ambiguous_response_is_uncertain():
    """Suspension **non confirmée** (`updated` omis) ⇒ `uncertain` : reste reprenable."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.silent_update = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.suspend_account(ADDRESS, expected_id="a1")
        assert exc.value.uncertain is True

    asyncio.run(scenario())


def test_suspend_account_refusal_is_certain_and_changes_nothing():
    """Refus (`notUpdated`, HTTP 200) : coupure **certaine** d'avoir échoué, rien écrit."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.refuse_update = True
        async with admin_for(fake) as admin:
            with pytest.raises(JMAPError) as exc:
                await admin.suspend_account(ADDRESS, expected_id="a1")
        assert exc.value.uncertain is False
        assert fake.fields.get("a1", {}).get("permissions") is None

    asyncio.run(scenario())


def test_suspend_account_absent_returns_false():
    async def scenario():
        fake = FakeStalwart({})
        async with admin_for(fake) as admin:
            assert await admin.suspend_account(ADDRESS, expected_id="a1") is False
        assert fake.updates == []

    asyncio.run(scenario())


# --- Réactivation : lever **nos** coupures sans écraser les autres ----------

def test_reactivate_account_restores_inherit_when_only_our_cuts_were_set():
    """Coupure **sans autres permissions** : la réactivation revient à `Inherit`."""
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        async with admin_for(fake) as admin:
            await admin.suspend_account(ADDRESS, expected_id="a1")
            assert await admin.reactivate_account(ADDRESS, "secret", expected_id="a1") is True
        assert fake.fields["a1"]["permissions"] == {"@type": "Inherit"}
        assert fake.passwords[ADDRESS] == "secret"

    asyncio.run(scenario())


def test_reactivate_account_preserves_other_permissions():
    """Compte portant d'**autres** permissions : on lève **nos** coupures par chemin,
    sans écraser les permissions étrangères.
    """
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.fields["a1"] = {
            "permissions": {
                "@type": "Merge",
                "disabledPermissions": {
                    "otherFeature": True,
                    **{name: True for name in SUSPENDED_PERMISSIONS},
                },
            }
        }
        async with admin_for(fake) as admin:
            assert await admin.reactivate_account(ADDRESS, "secret", expected_id="a1") is True
        disabled = fake.fields["a1"]["permissions"]["disabledPermissions"]
        assert "otherFeature" in disabled            # permission étrangère préservée
        for name in SUSPENDED_PERMISSIONS:
            assert name not in disabled              # nos coupures levées
        assert fake.passwords[ADDRESS] == "secret"

    asyncio.run(scenario())


# --- Preuve de propriété par le **secret** ---------------------------------

def test_identify_account_proves_ownership_by_the_secret():
    """`identify_account` rend l'identifiant **seulement** si le secret prévu ouvre le compte.

    Une **adresse identique ne suffit pas** : un secret différent (ou une adresse
    inconnue) n'ouvre aucune session ⇒ `None`.
    """
    async def scenario():
        fake = FakeStalwart({"a1": ADDRESS})
        fake.passwords[ADDRESS] = "prevu"
        async with admin_for(fake) as admin:
            assert await admin.identify_account(ADDRESS, "prevu") == "a1"
            assert await admin.identify_account(ADDRESS, "autre") is None
            assert await admin.identify_account("inconnu@hotel.localhost", "prevu") is None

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
