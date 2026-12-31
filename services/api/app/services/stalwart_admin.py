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

import copy
import re
from typing import Any, Callable, Iterable

from .jmap_client import CORE, MAIL, JMAP_ID, JMAPClient, JMAPError

STALWART = "urn:stalwart:jmap"

DOMAIN = "Domain"
ACCOUNT = "Account"
LISTENER = "NetworkListener"
MTA_ROUTE = "MtaRoute"
MTA_OUTBOUND_STRATEGY = "MtaOutboundStrategy"

# Identifiant **fixe** du singleton `MtaOutboundStrategy`. Les singletons Stalwart
# ne répondent **pas** à `/query` (`unknownMethod`) : on les lit par `/get` sur cet
# identifiant, puis on met à jour l'objet lu.
SINGLETON_ID = "singleton"

# Règle sortante **d'origine** de Stalwart : la remise **locale** reste dans les
# boîtes du serveur, **tout le reste** part par la route MX directe (`mx`). C'est
# l'expression que `restore_outbound_route` réinstalle — la « route MX directe »
# reste donc disponible après la sélection d'un relais sortant.
DEFAULT_OUTBOUND_ROUTE: dict[str, Any] = {
    "match": {"0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"}},
    "else": "'mx'",
}

# Forme **normale** d'un domaine de relais retenu pour Brevo. Le domaine est inséré
# dans l'expression Stalwart (entre guillemets simples) : le contrôle refuse tout ce
# qui pourrait sortir de la chaîne (guillemets, espaces, opérateurs) avant écriture.
_RELAY_DOMAIN_PATTERN = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
)

# Règle de **remise locale** canonique : un destinataire hébergé est livré dans les
# boîtes du serveur, **toujours** en premier.
_LOCAL_RULE: dict[str, Any] = {
    "if": "is_local_domain(rcpt_domain)",
    "then": "'local'",
}

# Forme des branches **générées** par l'activation Brevo : « expéditeur authentifié
# côté serveur **et** domaine d'enveloppe donné ». Sert uniquement à **reconnaître**
# nos propres branches lors d'une réactivation (pour en remplacer une série obsolète)
# — jamais à écarter une règle de l'opérateur, dont la condition diffère.
_RELAY_BRANCH_PATTERN = re.compile(
    r"^source == 'authenticated' && sender_domain == '[^']+'$"
)

# Nom de route **par défaut** du relais Brevo de l'hôtel pilote. La route est
# **dédiée** à ce provisioning : on ne la confond **pas** avec une route de
# l'opérateur — voir `RELAY_ROUTE_DESCRIPTION`.
DEFAULT_RELAY_NAME = "brevo-hotel-pilote"

# `description` **réservée** qui **signe** la route sortante **gérée** par ce
# provisioning. Le **nom seul** ne suffit **pas** à reconnaître notre route : une
# route de l'opérateur peut porter le même nom tout en pointant ailleurs. On écrit
# cette `description` à la **création** et on ne **réutilise** (mise à jour
# idempotente) **qu'**une route qui la porte — toute route homonyme **sans** ce
# marqueur est une **collision** (`RelayNameConflict`) : l'activation s'arrête
# **avant tout `/set`**, route et stratégie sortante laissées **intactes**.
RELAY_ROUTE_DESCRIPTION = "pierre:managed-outbound-relay"


def _match_key_order(key: Any) -> tuple[int, Any]:
    """Ordre des clés de `match` : numérique croissant, puis clés non numériques.

    Stalwart évalue les branches de `match` dans l'ordre de leurs clés : on préserve
    donc l'**ordre relatif d'origine** des règles existantes lors de la reprise.
    """
    try:
        return (0, int(key))
    except (TypeError, ValueError):
        return (1, str(key))


# Permissions Stalwart coupées par une **suspension** (`permissions` du compte).
# `authenticate` ferme toute connexion (JMAP, IMAP, SMTP de soumission) ; les deux
# suivantes coupent la **réception** et l'**émission** SMTP, y compris pour une
# session déjà authentifiée. Les **données** (messages, dossiers, brouillons) ne
# sont **pas** touchées : seule l'autorisation l'est.
SUSPENDED_PERMISSIONS = ("authenticate", "emailReceive", "emailSend")

# Relais sortant (soumission + STARTTLS) attendu par l'application. Stalwart ne
# définit par défaut qu'un écouteur `submissions` sur 465 (TLS implicite) : 587
# n'existe pas tant qu'il n'est pas créé explicitement.
SUBMISSION_PORT = 587


class AccountConflict(Exception):
    """L'adresse existe déjà dans Stalwart **sans preuve de propriété** côté Pierre.

    On ne modifie **ni** les identifiants **ni** les messages du compte distant :
    l'appelant doit répondre un **conflit** plutôt que d'écraser un compte qui
    n'est pas le sien.
    """

    def __init__(self, address: str):
        super().__init__(f"Compte Stalwart déjà présent : {address}")
        self.address = address


class RelayNameConflict(Exception):
    """Le nom de route demandé est déjà pris par une route **non gérée**.

    On n'écrase **jamais** une route de l'opérateur : l'activation s'arrête **avant
    tout `/set`** — la route homonyme et la stratégie sortante restent **intactes**.
    Une route homonyme n'est réutilisée **que** si elle est **reconnue** comme la
    route dédiée (voir `RELAY_ROUTE_DESCRIPTION`).
    """

    def __init__(self, name: str):
        super().__init__(
            f"Route sortante « {name} » déjà présente et non reconnue comme gérée : "
            "activation interrompue, route et stratégie sortante laissées intactes."
        )
        self.name = name


def _reject_refusals(
    result: dict[str, Any], *, create: Any = None, update: Any = None, destroy: Any = None
) -> None:
    """Lève si un `/set` a renvoyé un refus **dans** la réponse (HTTP 200).

    Un HTTP 200 peut porter un échec dans `notCreated`/`notUpdated`/
    `notDestroyed` : le transport a réussi, **l'opération non**. Sans cette
    vérification, l'application croirait la boîte créée, suspendue ou détruite
    alors que Stalwart l'a refusé. Le refus relevé est **certain** (le serveur a
    répondu) : l'appelant conserve alors un état **reprenable**.
    """
    for kind, target in (
        ("notCreated", create),
        ("notUpdated", update),
        ("notDestroyed", destroy),
    ):
        if target is None:
            continue
        failures = result.get(kind) or {}
        if not isinstance(failures, dict) or not failures:
            continue
        first = next(iter(failures.values()))
        reason = (first or {}).get("type") if isinstance(first, dict) else None
        raise JMAPError(f"{kind}:{reason or kind}")


def _permissions_type(permissions: Any) -> str | None:
    """`@type` d'un bloc `permissions` Stalwart (`Inherit`, `Merge`, `Replace`…), ou `None`.

    Distingue un compte **sans** permission personnalisée (`Inherit` : écrire un
    bloc `Merge` neuf est sûr, il n'y a rien à écraser) d'un compte qui porte déjà
    un bloc `Merge` **ou** `Replace` (on doit alors patcher par **chemin** pour ne
    ni écraser le mode ni les autres réglages du compte).
    """
    if isinstance(permissions, dict):
        value = permissions.get("@type")
        if isinstance(value, str):
            return value
    return None


def _permissions_snapshot(permissions: Any) -> dict[str, Any]:
    """État de **référence** d'un bloc `permissions` (copie sérialisable).

    Rend le bloc **tel que lu** — `{"@type": "Inherit"}` quand le compte n'en
    porte aucun. C'est cet état qui est **conservé avant la première écriture
    distante** : la réactivation ne lève ensuite que les coupures **ajoutées**,
    jamais une permission déjà refusée avant la suspension. Une relance après un
    timeout ou une réponse ambiguë réutilise **ce même** état de référence.
    """
    if isinstance(permissions, dict):
        return copy.deepcopy(permissions)
    return {"@type": "Inherit"}


def _disabled_names(permissions: Any) -> set[str]:
    """Noms des permissions **explicitement refusées** (`disabledPermissions` vraie)."""
    if isinstance(permissions, dict):
        disabled = permissions.get("disabledPermissions")
        if isinstance(disabled, dict):
            return {name for name, value in disabled.items() if value}
    return set()


def _confirm_updated(result: dict[str, Any], target_id: str) -> None:
    """Confirme qu'une modification a **réellement** porté sur `target_id`.

    RFC 8620 « /set » : `updated` associe l'identifiant modifié à ses propriétés
    renvoyées par le serveur — une valeur `null` **confirme** la modification
    (aucune propriété serveur à revenir). Un identifiant **absent**, un `updated`
    vide ou manquant laisse l'opération **non confirmée** : on lève
    `JMAPError(uncertain=True)`, que l'appelant traduit en état **reprenable**
    plutôt qu'en réussite supposée.
    """
    updated = result.get("updated")
    if not isinstance(updated, dict) or target_id not in updated:
        raise JMAPError("updateUnconfirmed", uncertain=True)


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

    async def _set(
        self,
        object_type: str,
        *,
        create: Any = None,
        update: Any = None,
        destroy: Any = None,
    ) -> dict[str, Any]:
        """`x:{type}/set` avec un seul jeu d'arguments, résultat **brut** renvoyé.

        Le contrôle des refus (`notCreated`/`notUpdated`/`notDestroyed`) est fait
        par l'appelant, qui sait quel objet il visait.
        """
        arguments: dict[str, Any] = {}
        if create is not None:
            arguments["create"] = create
        if update is not None:
            arguments["update"] = update
        if destroy is not None:
            arguments["destroy"] = destroy
        return await self.admin_call(f"x:{object_type}/set", **arguments)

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
        created = await self._set(
            DOMAIN, create={"new": {"@type": "Domain", "name": name}}
        )
        _reject_refusals(created, create="new")
        return created["created"]["new"]["id"]

    async def ensure_account(
        self,
        address: str,
        password: str,
        *,
        description: str | None = None,
        reset_password: bool = True,
        expected_id: str | None = None,
    ) -> str:
        """Garantit le compte d'une adresse, **sans jamais écraser** un compte tiers.

        ``expected_id`` est l'identifiant **déjà enregistré** côté Pierre pour cette
        boîte (preuve de propriété) :

        * compte **absent** ⇒ création (refus `notCreated` détecté) ;
        * compte **présent** et `expected_id` **égal** ⇒ c'est le nôtre : on
          réaffirme le mot de passe (reprise) et on renvoie son identifiant ;
        * compte **présent** mais `expected_id` **absent ou différent** ⇒
          `AccountConflict` : Pierre ne peut pas prouver qu'il gère ce compte, on
          ne touche **ni** ses identifiants **ni** ses messages.
        """
        local, separator, domain = address.partition("@")
        if not local or not separator or not domain:
            raise ValueError(f"Adresse de messagerie invalide : {address!r}")

        domain_id = await self.ensure_domain(domain)
        existing = (await self.accounts()).get(address)
        if existing is not None:
            current_id = existing.get("id")
            if expected_id is None or current_id != expected_id:
                raise AccountConflict(address)
            # Le compte est bien le nôtre : on peut réaffirmer le mot de passe.
            if reset_password:
                await self.set_password(current_id, password)
            return current_id

        fields: dict[str, Any] = {
            "@type": "User",
            "name": local,
            "domainId": domain_id,
            "credentials": {"0": {"@type": "Password", "secret": password}},
        }
        if description:
            fields["description"] = description
        created = await self._set(ACCOUNT, create={"new": fields})
        try:
            _reject_refusals(created, create="new")
        except JMAPError:
            # Course d'unicité : un autre acteur a créé la même adresse entre notre
            # lecture et notre écriture (Stalwart refuse alors en `notCreated`). On
            # relit : si le compte est désormais là, la **preuve de propriété**
            # s'applique comme pour un compte préexistant — sans preuve, conflit.
            if (await self.accounts()).get(address) is not None:
                raise AccountConflict(address) from None
            raise
        return created["created"]["new"]["id"]

    async def set_password(self, account_id: str, password: str) -> None:
        result = await self._set(
            ACCOUNT, update={account_id: {"credentials/0/secret": password}}
        )
        _reject_refusals(result, update=account_id)
        # Le changement n'est retenu que si le **même** identifiant est confirmé
        # dans `updated` (une réponse vide ou ambiguë n'est **pas** une réussite).
        _confirm_updated(result, account_id)

    async def identify_account(self, address: str, password: str) -> str | None:
        """Identifiant du compte distant **prouvé par le secret prévu** pour la boîte.

        Une **adresse identique ne suffit pas** à rattacher un compte existant : on
        ouvre une session JMAP avec l'adresse et le mot de passe **prévus** par
        Pierre et on lit le compte principal (`primaryAccounts`). Si le secret ouvre
        un compte, son identifiant est rendu — **preuve** que le compte distant est
        bien celui créé pour cette boîte (il a été créé avec ce secret). Sinon
        `None` : aucun compte prouvé (secret différent, compte tiers, compte absent
        ou suspendu) — **rien n'est modifié** par cette lecture.
        """
        if not address or not password:
            return None
        probe = JMAPClient(
            self.http,
            address,
            password,
            self.session_url,
            endpoint_origin=self.endpoint_origin,
        )
        try:
            data = await probe.session()
        except JMAPError:
            return None
        accounts = data.get("primaryAccounts") or {}
        for capability in (MAIL, STALWART, CORE):
            account_id = accounts.get(capability)
            if isinstance(account_id, str) and JMAP_ID.fullmatch(account_id):
                return account_id
        return None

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

    async def _outbound_strategy(self) -> dict[str, Any] | None:
        """Le singleton de stratégie sortante, lu **directement** par son identifiant.

        Les singletons Stalwart (dont `MtaOutboundStrategy`) ne sont **pas**
        interrogeables par `/query` : le serveur répond `unknownMethod`. On lit donc
        l'objet par `/get` sur l'identifiant fixe (`singleton`) — **la lecture
        précède toujours la mise à jour**, jamais une création à l'aveugle.
        """
        result = await self.admin_call(
            f"x:{MTA_OUTBOUND_STRATEGY}/get", ids=[SINGLETON_ID]
        )
        strategies = result.get("list") or []
        return strategies[0] if strategies else None

    async def outbound_route_expression(self) -> dict[str, Any] | None:
        """Expression `route` **actuelle** de la stratégie sortante (`None` si absente).

        Lue **avant** toute sélection de relais : c'est la « règle précédente » que
        `restore_outbound_route` sait réinstaller.
        """
        strategy = await self._outbound_strategy()
        if strategy is None:
            return None
        route = strategy.get("route")
        return copy.deepcopy(route) if isinstance(route, dict) else None

    async def restore_outbound_route(self, expression: dict[str, Any] | None = None) -> None:
        """Rétablit **explicitement** une expression `route` sur le singleton.

        Sans argument, la règle **d'origine** de Stalwart est réinstallée
        (`DEFAULT_OUTBOUND_ROUTE` : remise locale puis route MX directe) — c'est la
        « restauration » qui rend la remise MX directe de nouveau effective après
        qu'un relais sortant a été sélectionné. Avec une expression **conservée**
        (capturée par `on_previous`), c'est **exactement** elle qui est réinstallée,
        y compris une règle **personnalisée** d'origine.

        La lecture précède l'écriture (singleton lu par son identifiant ; absent ⇒
        erreur) ; la modification est **confirmée** (`notUpdated` traité comme un
        échec, identifiant visé absent de `updated` ⇒ non confirmé) puis la
        stratégie est **relue** pour vérifier la règle effective avant de rendre
        la main.
        """
        strategy = await self._outbound_strategy()
        if strategy is None:
            raise JMAPError("outboundStrategyMissing")
        restored = (
            copy.deepcopy(expression)
            if expression is not None
            else copy.deepcopy(DEFAULT_OUTBOUND_ROUTE)
        )
        target_id = strategy.get("id") or SINGLETON_ID
        result = await self._set(
            MTA_OUTBOUND_STRATEGY, update={target_id: {"route": restored}}
        )
        _reject_refusals(result, update=target_id)
        _confirm_updated(result, target_id)
        confirmed = await self._outbound_strategy()
        if confirmed is None or confirmed.get("route") != restored:
            raise JMAPError("outboundRouteUnconfirmed", uncertain=True)

    async def ensure_outbound_relay(
        self,
        *,
        host: str,
        password_variable: str,
        name: str,
        domains: Iterable[str],
        port: int = SUBMISSION_PORT,
        username: str = "",
        implicit_tls: bool = False,
        on_previous: Callable[[dict], None] | None = None,
    ) -> bool:
        """Garantit la route sortante `Relay` vers un prestataire SMTP authentifié.

        C'est le **troisième trajet** du courrier, distinct de la réception (25) et
        de la soumission interne (587, Pierre → Stalwart) : la remise **Stalwart →
        boîte externe**, qui passe par le prestataire SMTP retenu.

        Deux effets, **idempotents** :

        1. la route `Relay` nommée `name` pointe `host:port` (SMTP, STARTTLS par
           défaut ou TLS implicite) ; l'authentification est `Basic` et le mot de
           passe est **lu par Stalwart** dans **sa propre** variable
           d'environnement `password_variable` — aucun secret n'est transmis ici,
           ni écrit en base ni en dépôt ;
        2. l'expression `route` de la stratégie sortante applique la règle
           **restrictive** : le courrier d'un domaine **hébergé** reste `local`
           (remise dans les boîtes du serveur, **en priorité**) ; un courrier
           **distant** n'est remis au relais que si l'**expéditeur est authentifié
           côté serveur** (`source == 'authenticated'`) **et** que le domaine de
           l'**enveloppe** (`sender_domain`) est **activé** (`domains`). Les
           **règles conditionnelles existantes** de la stratégie sont **conservées à
           l'identique**, dans leur ordre d'origine, suivies de leur `else`
           d'origine : pour tout message **hors** du périmètre Brevo, la route
           sélectionnée reste **celle d'avant**. Un simple en-tête `From` ou un
           message entrant non authentifié ne peut donc **pas** sélectionner le
           relais ; la règle précédente est capturée avant l'écriture et
           `restore_outbound_route` la réinstalle.

        ``on_previous`` reçoit la règle `route` **d'avant** la sélection (ou la
        règle d'origine si la stratégie n'en portait pas) : l'appelant peut la
        **conserver** pour une restauration explicite ultérieure.

        La route gérée est **reconnue** par sa `description` **réservée**
        (`RELAY_ROUTE_DESCRIPTION`), **pas** par son seul nom : si le nom demandé est
        **déjà pris** par une route qui ne porte **pas** ce marqueur (route tierce ou
        provenance ambiguë), l'activation **s'arrête avant tout `/set`** en levant
        `RelayNameConflict` — la route homonyme et la stratégie sortante restent
        **intactes**.

        Renvoie `True` si la route a été **créée** (`False` si elle existait déjà
        et a seulement été mise à jour).
        """
        if not host:
            raise ValueError("Un relais sortant exige un hôte.")
        if not name:
            raise ValueError("Un relais sortant exige un nom de route.")
        active_domains = tuple(domains or ())
        if not active_domains:
            raise ValueError("Un relais sortant exige au moins un domaine activé.")

        # La stratégie est **lue avant toute écriture** : sans singleton lisible,
        # l'activation s'arrête **ici**, avant même de créer la route — rien n'est
        # laissé à moitié posé.
        strategy = await self._outbound_strategy()
        if strategy is None:
            raise JMAPError("outboundStrategyMissing")

        # Règle sortante **précédente** capturée **avant** toute écriture : c'est
        # elle que l'appelant restaure pour revenir à la remise MX directe (ou à
        # une règle personnalisée déjà en place).
        current_route = strategy.get("route")
        previous = copy.deepcopy(current_route) if isinstance(current_route, dict) else None
        route_expression = self._relay_route_expression(
            name, domains=active_domains, previous_route=previous
        )

        fields: dict[str, Any] = {
            "@type": "Relay",
            "name": name,
            "host": host,
            "port": port,
            "protocol": "smtp",
            "implicitTls": implicit_tls,
            # `description` **réservée** : elle **signe** la route gérée par ce
            # provisioning et permet de la **reconnaître** lors d'une réactivation.
            # Le **nom seul** ne suffit pas (voir `RELAY_ROUTE_DESCRIPTION`).
            "description": RELAY_ROUTE_DESCRIPTION,
            "auth": (
                {
                    "@type": "Basic",
                    "username": username,
                    "secret": {
                        "@type": "EnvironmentVariable",
                        "variableName": password_variable,
                    },
                }
                if username
                else {"@type": "None"}
            ),
        }

        # Contrôle **avant tout `/set`** sur la route. On n'écrase **jamais** une route
        # de l'opérateur : si le nom demandé est **déjà pris** par une route qui **ne
        # porte pas** notre marqueur `description`, c'est une **collision** — une
        # règle de l'opérateur qui pointerait vers cette route continuerait de la
        # **nommer** tout en voyant son courrier partir ailleurs. On s'arrête donc
        # **ici**, avant la moindre écriture : la route homonyme et la stratégie
        # sortante restent **intactes**.
        existing = {route.get("name"): route for route in await self._objects(MTA_ROUTE)}
        route = existing.get(name)
        if route is None:
            created = True
            # Si le nom est pris **entre la lecture et l'écriture**, Stalwart refuse
            # la création : on **garde l'erreur** (`_reject_refusals`) et la route
            # existante reste **intacte**.
            written = await self._set(MTA_ROUTE, create={"new": fields})
            _reject_refusals(written, create="new")
        elif route.get("description") == RELAY_ROUTE_DESCRIPTION:
            # Route **déjà gérée** par ce provisioning : réutilisation
            # **idempotente** des réglages, sans recréer la route.
            created = False
            # `name` est **en lecture seule** côté Stalwart : le renvoyer dans un
            # `update` fait refuser **tout** le patch (`invalidPatch: Cannot modify
            # read-only property`). On ne met à jour que les champs **mutables** ;
            # la route **réutilisée** garde son nom.
            update_fields = {key: value for key, value in fields.items() if key != "name"}
            written = await self._set(MTA_ROUTE, update={route["id"]: update_fields})
            _reject_refusals(written, update=route["id"])
        else:
            # Route homonyme **non reconnue** comme gérée (tierce ou provenance
            # ambiguë) : **collision**, on n'écrit rien.
            raise RelayNameConflict(name)

        # Activation : peut échouer **après** l'écriture de la route. L'état effectif
        # est alors relu pour signaler clairement ce qui reste en place.
        try:
            await self._select_route(name, domains=active_domains, strategy=strategy)
        except JMAPError as exc:
            effective = await self._safe_outbound_route()
            if effective == route_expression:
                raise JMAPError("relayActivatedDespiteError", uncertain=True) from exc
            raise JMAPError("relayLeftoverRoute", uncertain=True) from exc

        if on_previous is not None:
            on_previous(
                previous if previous is not None else copy.deepcopy(DEFAULT_OUTBOUND_ROUTE)
            )
        return created

    @staticmethod
    def _relay_route_expression(
        name: str, *, domains: Iterable[str], previous_route: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Expression `route` **additive** : locale d'abord, relais Brevo, puis les
        règles **existantes** dans leur ordre d'origine.

        Ordre de construction — décisif, car Stalwart retient la **première**
        branche dont la condition est vraie :

        1. **Remise locale** (`is_local_domain`) : un destinataire hébergé reste
           livré dans les boîtes du serveur, en priorité.
        2. **Relais Brevo** : le courrier distant d'un expéditeur **authentifié
           côté serveur** (`source == 'authenticated'`) dont le domaine
           d'**enveloppe** (`sender_domain`) est **activé** est remis au relais.
        3. **Règles conditionnelles existantes** de ``previous_route``, recopiées
           **à l'identique** dans leur **ordre relatif d'origine**, suivies de leur
           `else` d'origine.

        L'activation **n'écrase donc pas** une stratégie personnalisée : pour tout
        message **hors** du périmètre Brevo, la route sélectionnée reste **celle
        d'avant**. Une **réactivation** ne remplace que les branches Brevo
        (`_RELAY_BRANCH_PATTERN`) : une règle devenue **obsolète** (liste de domaines
        changée) disparaît, **sans** affecter les règles de l'opérateur — y compris
        une branche qui réutiliserait le nom du relais avec une autre condition.
        """
        match: dict[str, Any] = {}
        # 1) Remise locale, **toujours** en premier.
        match["0"] = copy.deepcopy(_LOCAL_RULE)
        index = 1
        # 2) Relais Brevo — une branche par domaine activé.
        for domain in domains:
            normalized = (domain or "").strip().lower()
            if not _RELAY_DOMAIN_PATTERN.fullmatch(normalized):
                raise ValueError(f"Domaine de relais invalide : {domain!r}")
            match[str(index)] = {
                "if": f"source == 'authenticated' && sender_domain == '{normalized}'",
                "then": f"'{name}'",
            }
            index += 1
        # 3) Règles **existantes** reprises à l'identique, dans leur ordre d'origine,
        #    en écartant la remise locale (déjà placée) et les branches Brevo
        #    **obsolètes** (remplacées à l'étape 2). Les règles de l'opérateur sont
        #    préservées telles quelles.
        previous_match = previous_route.get("match") if isinstance(previous_route, dict) else None
        if isinstance(previous_match, dict):
            for key in sorted(previous_match, key=_match_key_order):
                branch = previous_match[key]
                if branch == _LOCAL_RULE:
                    continue
                if (
                    isinstance(branch, dict)
                    and branch.get("then") == f"'{name}'"
                    and isinstance(branch.get("if"), str)
                    and _RELAY_BRANCH_PATTERN.fullmatch(branch["if"])
                ):
                    continue
                match[str(index)] = copy.deepcopy(branch)
                index += 1
        fallback = (
            previous_route.get("else")
            if isinstance(previous_route, dict)
            and isinstance(previous_route.get("else"), str)
            else "'mx'"
        )
        return {"match": match, "else": fallback}

    async def _safe_outbound_route(self) -> dict[str, Any] | None:
        """Expression `route` effective, ou `None` si la relecture échoue.

        Sert à **signaler l'état réel** après une activation qui a échoué : la
        relecture ne doit jamais masquer l'erreur d'origine par une seconde erreur.
        """
        try:
            return await self.outbound_route_expression()
        except JMAPError:
            return None

    async def _select_route(
        self, name: str, *, domains: Iterable[str], strategy: dict[str, Any] | None = None
    ) -> None:
        """Fait pointer la stratégie sortante vers la route `name` (règle **restrictive**).

        Le domaine **hébergé** reste `local` ; le relais n'est sélectionné que pour
        un expéditeur **authentifié** d'un domaine **activé** ; tout autre cas garde
        la règle `else` précédente. La stratégie est un **singleton** : on la **lit**
        par son identifiant (jamais une interrogation par `/query`, qui répondrait
        `unknownMethod`), puis on la **met à jour** par `/set update`. Un singleton
        absent **arrête** l'activation (erreur explicite) plutôt que d'être recréé à
        l'aveugle ; la modification est **confirmée** puis la stratégie **relue**
        pour vérifier la règle effective avant d'annoncer un succès.
        """
        if strategy is None:
            strategy = await self._outbound_strategy()
        if strategy is None:
            raise JMAPError("outboundStrategyMissing")
        current_route = strategy.get("route")
        route_expression = self._relay_route_expression(
            name,
            domains=domains,
            previous_route=current_route if isinstance(current_route, dict) else None,
        )
        target_id = strategy.get("id") or SINGLETON_ID
        result = await self._set(
            MTA_OUTBOUND_STRATEGY, update={target_id: {"route": route_expression}}
        )
        _reject_refusals(result, update=target_id)
        _confirm_updated(result, target_id)
        confirmed = await self._outbound_strategy()
        if confirmed is None or confirmed.get("route") != route_expression:
            raise JMAPError("outboundRouteUnconfirmed", uncertain=True)

    async def suspend_account(
        self,
        address: str,
        *,
        expected_id: str | None = None,
        reference: Any = None,
        on_reference: Callable[[dict], None] | None = None,
    ) -> bool:
        """Coupe les **accès** d'un compte **sans le supprimer**.

        La coupure porte sur le champ `permissions` du compte : on **désactive**
        `authenticate`, `emailReceive` et `emailSend` (voir `SUSPENDED_PERMISSIONS`),
        ce qui ferme toute connexion (JMAP, IMAP, SMTP de soumission) et coupe la
        réception et l'émission SMTP — y compris pour une session **déjà ouverte**.
        Les **données** (messages, dossiers, brouillons) sont **conservées**, et le
        mot de passe n'est **pas** touché : changer seul le secret ne couperait ni
        une session déjà authentifiée ni la réception.

        Trois modes de bloc `permissions` sont traités **explicitement** :

        * `Inherit` (aucune permission personnalisée) ⇒ on écrit un bloc `Merge`
          **neuf** — un patch de chemin y est inopérant, et il n'y a **rien** à
          écraser ;
        * `Merge` **ou** `Replace` (permissions déjà personnalisées) ⇒ on **patche
          par chemin** (`permissions/disabledPermissions/<nom>`) : le **mode**
          (`@type`) et les **autres réglages** du compte ne sont **pas** écrasés.

        ``expected_id`` est la **preuve de propriété** : l'identifiant distant déjà
        enregistré. Un compte trouvé sans preuve (`expected_id` absent) ou dont
        l'identifiant diffère n'est **pas** le nôtre ⇒ `AccountConflict` (on ne
        touche pas un compte tiers).

        ``reference`` est l'**état de référence** (bloc `permissions` d'**avant** la
        coupure) **déjà conservé** par l'appelant : fourni, il est utilisé tel quel —
        une **relance** après un timeout ou une réponse ambiguë **garde** donc ce
        même état de référence au lieu de relire un bloc déjà coupé. Absent, le bloc
        courant est lu maintenant et **remis au rappel** ``on_reference`` **avant la
        première écriture distante**, à charge pour l'appelant de le **conserver**
        durablement.

        La modification n'est retenue que si la **confirmation JMAP** de
        l'identifiant visé est présente ; sinon `JMAPError(uncertain=True)` — la
        coupure reste **reprenable**. Renvoie `True` si un compte existait.
        """
        account = (await self.accounts()).get(address)
        if account is None:
            return False
        if expected_id is None or account.get("id") != expected_id:
            raise AccountConflict(address)
        account_id = account["id"]
        permissions = account.get("permissions")
        mode = _permissions_type(permissions)

        if reference is None:
            # Première écriture : on fige l'état de référence **avant** de parler au
            # serveur, pour que la réactivation ne lève que nos propres coupures.
            reference = _permissions_snapshot(permissions)
            if on_reference is not None:
                on_reference(reference)
        else:
            reference = _permissions_snapshot(reference)

        if mode in ("Merge", "Replace"):
            # Bloc personnalisé : patch par **chemin** — ni le mode ni les autres
            # permissions (`enabledPermissions`, réglages) ne sont écrasés.
            update: dict[str, Any] = {
                f"permissions/disabledPermissions/{name}": True
                for name in SUSPENDED_PERMISSIONS
            }
        else:
            # `Inherit` : le patch de chemin est inopérant, on bascule vers `Merge`.
            update = {
                "permissions": {
                    "@type": "Merge",
                    "disabledPermissions": {
                        name: True for name in SUSPENDED_PERMISSIONS
                    },
                }
            }

        result = await self._set(ACCOUNT, update={account_id: update})
        _reject_refusals(result, update=account_id)
        _confirm_updated(result, account_id)
        return True

    @staticmethod
    def _lift_cuts(permissions: Any, reference: Any) -> dict[str, Any] | None:
        """Patch qui **lève uniquement** les coupures ajoutées par la suspension.

        * avec un **état de référence** : la coupure a soit **créé** le bloc
          (`Inherit` d'origine ⇒ retour à `Inherit` si le bloc courant est bien
          celui posé par la coupure), soit **ajouté** des entrées à un bloc
          `Merge`/`Replace` ⇒ on ne retire que les noms **absents** de la référence.
          Une permission **déjà refusée** avant la suspension **reste** donc refusée ;
        * sans référence (repli d'une suspension antérieure à l'enregistrement) : on
          lève nos noms présents ; un bloc ne portant **que** nos coupures et aucune
          permission activée revient à `Inherit`.

        Renvoie `None` quand il n'y a **rien** à lever.
        """
        if _permissions_type(permissions) is None:
            return None

        if reference is not None:
            snapshot = _permissions_snapshot(reference)
            if _permissions_type(snapshot) in (None, "Inherit"):
                if (
                    _permissions_type(permissions) == "Merge"
                    and _disabled_names(permissions) <= set(SUSPENDED_PERMISSIONS)
                    and not (permissions or {}).get("enabledPermissions")
                ):
                    return {"permissions": {"@type": "Inherit"}}
                added = list(SUSPENDED_PERMISSIONS)
            else:
                preserved = _disabled_names(snapshot)
                added = [name for name in SUSPENDED_PERMISSIONS if name not in preserved]
            if not added:
                return None
            return {f"permissions/disabledPermissions/{name}": None for name in added}

        disabled = _disabled_names(permissions)
        ours = [name for name in SUSPENDED_PERMISSIONS if name in disabled]
        if not ours:
            return None
        if (
            _permissions_type(permissions) == "Merge"
            and disabled <= set(SUSPENDED_PERMISSIONS)
            and not (permissions or {}).get("enabledPermissions")
        ):
            return {"permissions": {"@type": "Inherit"}}
        return {f"permissions/disabledPermissions/{name}": None for name in ours}

    async def reactivate_account(
        self,
        address: str,
        password: str,
        *,
        expected_id: str | None = None,
        reference: Any = None,
    ) -> bool:
        """Rend un compte suspendu de nouveau utilisable, **sans écraser** ses droits.

        On **lève** les coupures posées par la suspension puis on réaffirme le mot
        de passe **prévu** côté Pierre. La levée ne porte que sur ce que la
        suspension a **ajouté** (voir `_lift_cuts`) : une permission **déjà
        refusée** avant la suspension **reste** refusée, et le **mode** du bloc
        (`Inherit`/`Merge`/`Replace`) comme les autres réglages sont préservés.

        ``expected_id`` joue le même rôle de preuve de propriété que ci-dessus
        (absent ou différent ⇒ `AccountConflict`). ``reference`` est l'**état de
        référence** conservé à la suspension. La levée de coupure et le mot de passe
        n'agissent que si la **confirmation JMAP** de l'identifiant visé est
        présente ; sinon `JMAPError(uncertain=True)` — la réactivation reste
        **reprenable**. Renvoie `True` si un compte existait.
        """
        account = (await self.accounts()).get(address)
        if account is None:
            return False
        if expected_id is None or account.get("id") != expected_id:
            raise AccountConflict(address)
        account_id = account["id"]

        update = self._lift_cuts(account.get("permissions"), reference)
        if update is not None:
            result = await self._set(ACCOUNT, update={account_id: update})
            _reject_refusals(result, update=account_id)
            _confirm_updated(result, account_id)

        # Mot de passe **prévu** par Pierre, réaffirmé : aucune donnée n'est touchée.
        await self.set_password(account_id, password)
        return True

    async def remove_account(self, address: str, *, expected_id: str | None = None) -> bool:
        """Détruit le compte distant **après confirmation** de sa disparition.

        Un HTTP 200 **ne suffit pas** : on vérifie `notDestroyed` puis l'**absence
        réelle** du compte (relecture). Renvoie `True` si le compte est **absent**
        (détruit à l'instant ou déjà absent — absence fiable, la place peut être
        libérée). Lève `AccountConflict` si le compte trouvé n'est **pas prouvé**
        nôtre (`expected_id` absent ou différent), et `JMAPError(uncertain=True)`
        si la destruction n'est pas confirmée : la réservation locale reste alors
        **reprenable**.
        """
        account = (await self.accounts()).get(address)
        if account is None:
            return True
        if expected_id is None or account.get("id") != expected_id:
            raise AccountConflict(address)
        result = await self._set(ACCOUNT, destroy=[account["id"]])
        _reject_refusals(result, destroy=account["id"])
        if (await self.accounts()).get(address) is not None:
            # Le serveur a répondu, mais la relecture montre encore le compte :
            # destruction **non confirmée** — on ne libère pas la place.
            raise JMAPError("destroyUnconfirmed", uncertain=True)
        return True

    async def remove_domain(self, name: str) -> bool:
        domain = (await self.domains()).get(name)
        if domain is None:
            return False
        await self._set(DOMAIN, destroy=[domain["id"]])
        return True
