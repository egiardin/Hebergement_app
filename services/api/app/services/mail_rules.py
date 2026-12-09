"""Règles de classement et blocage d'expéditeur (T17) : modèle, Sieve, évaluation.

Les règles et la liste des **expéditeurs bloqués** sont **persistées côté serveur**
dans un script Sieve unique (Stalwart, RFC 9661) : le classement et le blocage
s'exécutent **à l'arrivée, navigateur fermé**. Les deux jeux d'entrées sont
embarqués dans des commentaires du script (JSON encodé en base64) : le script est
donc auto-descriptif et **aucune migration** n'est nécessaire (base gelée).

Ce module est **pur** pour tout ce qui ne touche pas le réseau : normalisation,
génération du script, lecture des commentaires et évaluation d'un message. Les
fonctions qui parlent à Stalwart (`load`, `save`, …) prennent un `JMAPClient` en
argument et restent sans dépendance FastAPI.
"""

from __future__ import annotations

import base64
import json
import re
from email.utils import parseaddr
from typing import Any

# Champs et opérateurs de critère admis (contrat §5).
CONDITION_FIELDS = frozenset(
    {"from", "to", "cc", "subject", "body", "size_over", "size_under"}
)
CONDITION_OPS = frozenset({"contains", "is", "not_contains", "not_is"})
ACTION_TYPES = frozenset(
    {"move", "label", "mark_read", "star", "delete", "forward"}
)
MATCH_MODES = frozenset({"all", "any"})

# Nom du script que l'interface gère ; un script actif portant un autre nom est
# laissé intact (on ne touche pas à un script Sieve écrit à la main).
RULES_NAME = "Pierre — règles"
COMMENT_PREFIX = "# pierre-rules-v1:"
# Blocage d'expéditeur (T17, tranche C) : la liste vit dans le **même** script
# actif que les règles, sous un commentaire dédié — les deux jeux d'entrées sont
# donc indépendants sans exiger un second script.
BLOCK_PREFIX = "# pierre-blocks-v1:"

BLOCK_SCOPES = frozenset({"address", "domain"})

MAX_RULES = 50
MAX_CONDITIONS = 20
MAX_ACTIONS = 20
MAX_BLOCKS = 200

# Propriétés lues sur un message pour évaluer les règles.
MESSAGE_PROPERTIES = [
    "id", "threadId", "subject", "from", "to", "cc", "preview", "size",
    "mailboxIds", "keywords",
]

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_DOMAIN = re.compile(
    r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+"
)


class RulesError(ValueError):
    """Règle refusée : la route la traduit en 422 avec ce message."""


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


def _text(value: Any, label: str, *, maximum: int = 500) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise RulesError(f"{label} est vide.")
    if len(text) > maximum:
        raise RulesError(f"{label} est trop long.")
    return text


def normalize(
    raw_rules: list[Any],
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> list[dict[str, Any]]:
    """Valide et normalise une liste de règles.

    `folder_names` associe identifiant public de dossier → **nom JMAP** réel,
    seul accepté par `fileinto`. `role_names` donne le nom des dossiers à rôle
    (utilisé pour l'action « Supprimer » → Corbeille).
    """
    if not isinstance(raw_rules, list):
        raise RulesError("La liste des règles est invalide.")
    if len(raw_rules) > MAX_RULES:
        raise RulesError(f"Trop de règles (maximum {MAX_RULES}).")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_rules):
        if not isinstance(raw, dict):
            raise RulesError("Une règle est illisible.")
        rule_id = str(raw.get("id") or f"r{index + 1}")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rule_id):
            raise RulesError("Identifiant de règle invalide.")
        if rule_id in seen:
            raise RulesError("Deux règles portent le même identifiant.")
        seen.add(rule_id)
        match = str(raw.get("match") or "all")
        if match not in MATCH_MODES:
            raise RulesError("Mode de correspondance invalide.")
        result.append({
            "id": rule_id,
            "name": _text(raw.get("name"), "Le nom de la règle", maximum=120),
            "enabled": bool(raw.get("enabled", True)),
            "match": match,
            "conditions": _normalize_conditions(raw.get("conditions")),
            "actions": _normalize_actions(raw.get("actions"), folder_names, role_names),
        })
    return result


def _normalize_conditions(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise RulesError("Une règle doit porter au moins un critère.")
    if len(raw) > MAX_CONDITIONS:
        raise RulesError(f"Trop de critères (maximum {MAX_CONDITIONS}).")
    conditions: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise RulesError("Un critère est illisible.")
        field = str(item.get("field") or "")
        if field not in CONDITION_FIELDS:
            raise RulesError(f"Critère inconnu : {field or '—'}.")
        op = str(item.get("op") or "contains")
        value = str(item.get("value") if item.get("value") is not None else "").strip()
        if field in ("size_over", "size_under"):
            if not re.fullmatch(r"[0-9]{1,12}", value):
                raise RulesError("La taille doit être un nombre d’octets.")
            op = "contains"  # sans effet pour une taille
        else:
            if op not in CONDITION_OPS:
                raise RulesError("Opérateur de critère inconnu.")
            if not value:
                raise RulesError("Un critère est vide.")
            if len(value) > 500:
                raise RulesError("Un critère est trop long.")
        conditions.append({"field": field, "op": op, "value": value})
    return conditions


def _normalize_actions(
    raw: Any, folder_names: dict[str, str], role_names: dict[str, str]
) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise RulesError("Une règle doit porter au moins une action.")
    if len(raw) > MAX_ACTIONS:
        raise RulesError(f"Trop d’actions (maximum {MAX_ACTIONS}).")
    actions: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise RulesError("Une action est illisible.")
        kind = str(item.get("type") or "")
        if kind not in ACTION_TYPES:
            raise RulesError(f"Action inconnue : {kind or '—'}.")
        value = str(item.get("value") if item.get("value") is not None else "").strip()
        if kind in ("move", "label"):
            if value not in folder_names:
                raise RulesError("Le dossier ou libellé visé est introuvable.")
        elif kind == "delete":
            if "trash" not in role_names:
                raise RulesError("Aucune corbeille n’est disponible pour cette adresse.")
            value = ""
        elif kind == "forward":
            if not _EMAIL.fullmatch(value):
                raise RulesError("L’adresse de transfert est invalide.")
        else:
            value = ""
        actions.append({"type": kind, "value": value})
    return actions


def normalize_blocks(raw_blocks: list[Any]) -> list[dict[str, Any]]:
    """Valide une liste d'expéditeurs bloqués (adresse exacte ou domaine).

    Chaque entrée produit un `discard; stop;` évalué **avant** les règles de
    classement : un expéditeur bloqué n'est ni conservé ni classé. Le blocage est
    **mono-boîte**, comme les règles (une adresse bloquée sur `contact@` ne l'est
    pas sur `reservations@`).
    """
    if not isinstance(raw_blocks, list):
        raise RulesError("La liste des expéditeurs bloqués est invalide.")
    if len(raw_blocks) > MAX_BLOCKS:
        raise RulesError(f"Trop d’expéditeurs bloqués (maximum {MAX_BLOCKS}).")
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for index, raw in enumerate(raw_blocks):
        if not isinstance(raw, dict):
            raise RulesError("Un expéditeur bloqué est illisible.")
        block_id = str(raw.get("id") or f"b{index + 1}")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", block_id):
            raise RulesError("Identifiant d’expéditeur bloqué invalide.")
        scope = str(raw.get("scope") or "address")
        if scope not in BLOCK_SCOPES:
            raise RulesError("Type de blocage inconnu : adresse ou domaine attendu.")
        value = str(
            raw.get("value") if raw.get("value") is not None else ""
        ).strip().casefold()
        if scope == "address":
            if not _EMAIL.fullmatch(value):
                raise RulesError("L’adresse à bloquer est invalide.")
        else:
            value = value.lstrip("@")
            if not _DOMAIN.fullmatch(value):
                raise RulesError("Le domaine à bloquer est invalide.")
        if (scope, value) in seen:
            raise RulesError("Le même expéditeur est bloqué deux fois.")
        seen.add((scope, value))
        result.append({"id": block_id, "scope": scope, "value": value})
    return result


# --------------------------------------------------------------------------- #
# Génération du script Sieve
# --------------------------------------------------------------------------- #


def _sieve_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _condition_test(condition: dict[str, str]) -> str:
    field, op, value = condition["field"], condition["op"], condition["value"]
    if field == "size_over":
        return f"size :over {int(value)}"
    if field == "size_under":
        return f"size :under {int(value)}"
    if field == "body":
        base = f"body :contains {_sieve_string(value)}"
    else:
        comparator = ":is" if op in ("is", "not_is") else ":contains"
        base = f"header {comparator} {_sieve_string(field)} {_sieve_string(value)}"
    if op in ("not_contains", "not_is"):
        return f"not ({base})"
    return base


def _action_statements(
    action: dict[str, str], folder_names: dict[str, str], role_names: dict[str, str]
) -> list[str]:
    kind, value = action["type"], action["value"]
    if kind == "move":
        # Déplacement exclusif : le message quitte la réception.
        return [f"fileinto {_sieve_string(folder_names[value])};"]
    if kind == "label":
        # Application d'un libellé : le message reste en réception.
        return [f"fileinto {_sieve_string(folder_names[value])};", "keep;"]
    if kind == "delete":
        return [f"fileinto {_sieve_string(role_names['trash'])};"]
    if kind == "mark_read":
        return ['addflag "\\Seen";']
    if kind == "star":
        return ['addflag "\\Flagged";']
    if kind == "forward":
        return [f"redirect {_sieve_string(value)};", "keep;"]
    raise RulesError(f"Action inconnue : {kind}.")  # pragma: no cover


def _block_test(block: dict[str, str]) -> str:
    """Test Sieve d'un blocage : adresse exacte (`:is`) ou domaine (`:domain`)."""
    if block["scope"] == "domain":
        return f'address :domain :is "from" {_sieve_string(block["value"])}'
    return f'address :is "from" {_sieve_string(block["value"])}'


def build_script(
    rules: list[dict[str, Any]],
    blocks: list[dict[str, Any]],
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> str:
    """Script Sieve complet : commentaires (règles + blocages) puis blocs `if`.

    Les **expéditeurs bloqués** sont traités en premier (`discard; stop;`) : un
    message bloqué n'est ni conservé ni classé. Un seul script actif par boîte ;
    les règles désactivées ne produisent aucun bloc. Les `require` ne listent que
    les extensions réellement employées (le blocage n'en exige aucune).
    """
    requires: list[str] = []

    def need(extension: str) -> None:
        if extension not in requires:
            requires.append(extension)

    block_sections: list[str] = []
    for block in blocks:
        test = _block_test(block)
        block_sections.append(
            f"# {block['value']}\nif {test} {{\n  discard;\n  stop;\n}}"
        )

    rule_sections: list[str] = []
    for rule in rules:
        if not rule["enabled"]:
            continue
        for action in rule["actions"]:
            if action["type"] in ("move", "label", "delete"):
                need("fileinto")
            elif action["type"] in ("mark_read", "star"):
                need("imap4flags")
        for condition in rule["conditions"]:
            if condition["field"] == "body":
                need("body")
        tests = [_condition_test(condition) for condition in rule["conditions"]]
        condition = (
            tests[0]
            if len(tests) == 1
            else f'{"anyof" if rule["match"] == "any" else "allof"} (\n    '
            + ",\n    ".join(tests)
            + "\n  )"
        )
        statements = [
            statement
            for action in rule["actions"]
            for statement in _action_statements(action, folder_names, role_names)
        ]
        body = "\n".join(f"  {statement}" for statement in statements)
        rule_sections.append(f"# {rule['name']}\nif {condition} {{\n{body}\n}}")

    header = (
        "# Pierre Workspace — règles de classement (T17), éditées depuis l’interface.\n"
        f"{_encode_rules(rules)}\n"
        f"{_encode_blocks(blocks)}\n"
    )
    sections: list[str] = []
    if block_sections:
        sections.append("# --- Expéditeurs bloqués\n" + "\n".join(block_sections))
    if rule_sections:
        sections.append("# --- Règles de classement\n" + "\n".join(rule_sections))
    if not sections:
        return header
    prefix = ""
    if requires:
        prefix = (
            f"require [{', '.join(_sieve_string(ext) for ext in sorted(requires))}];\n\n"
        )
    return header + prefix + "\n\n".join(sections) + "\n"


def _encode_rules(rules: list[dict[str, Any]]) -> str:
    payload = json.dumps({"rules": rules}, separators=(",", ":"), ensure_ascii=False)
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    return COMMENT_PREFIX + encoded


def _encode_blocks(blocks: list[dict[str, Any]]) -> str:
    payload = json.dumps({"blocks": blocks}, separators=(",", ":"), ensure_ascii=False)
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    return BLOCK_PREFIX + encoded


def parse_script(text: str | None) -> list[dict[str, Any]] | None:
    """Relit les règles depuis le commentaire du script ; `None` si absent.

    `None` (et non `[]`) distingue « script géré mais illisible » de « aucune
    règle » : l'appelant peut alors décider de ne pas écraser un script tiers.
    """
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith(COMMENT_PREFIX):
            encoded = line[len(COMMENT_PREFIX):].strip()
            try:
                payload = json.loads(
                    base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
                )
            except (ValueError, UnicodeError):
                return None
            rules = payload.get("rules") if isinstance(payload, dict) else None
            return rules if isinstance(rules, list) else None
    return None


def parse_blocks(text: str | None) -> list[dict[str, Any]] | None:
    """Relit les expéditeurs bloqués depuis leur commentaire ; `None` si absent."""
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith(BLOCK_PREFIX):
            encoded = line[len(BLOCK_PREFIX):].strip()
            try:
                payload = json.loads(
                    base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
                )
            except (ValueError, UnicodeError):
                return None
            blocks = payload.get("blocks") if isinstance(payload, dict) else None
            return blocks if isinstance(blocks, list) else None
    return None


# --------------------------------------------------------------------------- #
# Évaluation (prévisualisation et application rétroactive)
# --------------------------------------------------------------------------- #


def _address_text(values: Any) -> str:
    parts: list[str] = []
    for address in values or []:
        if not isinstance(address, dict):
            continue
        name = str(address.get("name") or "")
        email = str(address.get("email") or "")
        parts.append(f"{name} {email}".strip())
    return " ".join(part for part in parts if part)


def _address_emails(values: Any) -> list[str]:
    return [
        str(address.get("email") or "").casefold()
        for address in values or []
        if isinstance(address, dict)
    ]


def _field_text(message: dict[str, Any], field: str) -> str:
    if field == "subject":
        return str(message.get("subject") or "")
    if field == "body":
        # Approximation assumée : l'aperçu (`preview`) tient lieu de corps pour
        # éviter de télécharger chaque message lors de la prévisualisation.
        return str(message.get("preview") or "")
    return _address_text(message.get(field))


def matches_condition(message: dict[str, Any], condition: dict[str, str]) -> bool:
    field, op, value = condition["field"], condition["op"], condition["value"]
    if field == "size_over":
        return int(message.get("size") or 0) > int(value)
    if field == "size_under":
        return int(message.get("size") or 0) < int(value)
    needle = value.casefold()
    if op in ("is", "not_is") and field in ("from", "to", "cc"):
        hit = needle in _address_emails(message)
        return hit if op == "is" else not hit
    text = _field_text(message, field).casefold()
    if op == "is":
        return text.strip() == needle
    if op == "not_is":
        return text.strip() != needle
    if op == "not_contains":
        return needle not in text
    return needle in text


def matches_rule(message: dict[str, Any], rule: dict[str, Any]) -> bool:
    results = [
        matches_condition(message, condition) for condition in rule["conditions"]
    ]
    return all(results) if rule.get("match", "all") == "all" else any(results)


def evaluate(message: dict[str, Any], rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Règles **activées** qui correspondent à ce message, dans l'ordre."""
    return [
        rule
        for rule in rules
        if rule.get("enabled", True) and matches_rule(message, rule)
    ]


def _display_address(value: str) -> str:
    _, address = parseaddr(value)
    return address or value


def rule_patch(
    message: dict[str, Any],
    matched: list[dict[str, Any]],
    folder_ids: dict[str, str],
    role_ids: dict[str, str],
) -> dict[str, Any] | None:
    """Correctif JMAP équivalent aux actions des règles retenues.

    Combine les actions de toutes les règles correspondantes : `move` remplace le
    rangement, `label` ajoute, `delete` range dans la corbeille, `mark_read` et
    `star` posent des mots-clés. `None` si rien ne change.
    """
    mailboxes = dict(message.get("mailboxIds") or {})
    keywords: dict[str, Any] = {}
    changed = False
    for rule in matched:
        for action in rule["actions"]:
            kind, value = action["type"], action["value"]
            if kind == "move":
                mailbox_id = folder_ids.get(value)
                if mailbox_id is None:
                    continue
                if set(mailboxes) != {mailbox_id}:
                    mailboxes = {mailbox_id: True}
                    changed = True
            elif kind == "label":
                mailbox_id = folder_ids.get(value)
                if mailbox_id is None or mailbox_id in mailboxes:
                    continue
                mailboxes[mailbox_id] = True
                changed = True
            elif kind == "delete":
                trash = role_ids.get("trash")
                if trash is None or set(mailboxes) == {trash}:
                    continue
                mailboxes = {trash: True}
                changed = True
            elif kind == "mark_read":
                if not (message.get("keywords") or {}).get("$seen"):
                    keywords["keywords/$seen"] = True
                    changed = True
            elif kind == "star":
                if not (message.get("keywords") or {}).get("$flagged"):
                    keywords["keywords/$flagged"] = True
                    changed = True
            # `forward` n'a pas d'équivalent rétroactif : il s'applique à l'arrivée.
    if not changed:
        return None
    patch: dict[str, Any] = dict(keywords)
    if mailboxes != dict(message.get("mailboxIds") or {}):
        patch["mailboxIds"] = mailboxes
    return patch or None


def action_summary(
    rule: dict[str, Any], folder_names: dict[str, str], role_names: dict[str, str]
) -> list[dict[str, str]]:
    """Actions lisibles d'une règle (pour l'affichage de la prévisualisation)."""
    summary = []
    for action in rule["actions"]:
        kind, value = action["type"], action["value"]
        target = ""
        if kind in ("move", "label"):
            target = folder_names.get(value, "")
        elif kind == "delete":
            target = role_names.get("trash", "Corbeille")
        elif kind == "forward":
            target = value
        summary.append({"type": kind, "value": value, "target": target})
    return summary


# --------------------------------------------------------------------------- #
# Accès Stalwart (script géré)
# --------------------------------------------------------------------------- #


async def managed_script(client) -> dict[str, Any] | None:
    """Script actif géré par l'interface, s'il existe."""
    for script in await client.sieve_scripts():
        if script.get("isActive") and script.get("name") == RULES_NAME:
            return script
    return None


async def load_script_state(client) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Couple `(règles, blocages)` du script géré (`([], [])` si aucun script)."""
    script = await managed_script(client)
    if script is None:
        return [], []
    text = await client.sieve_script_content(script["blobId"])
    return (parse_script(text) or [], parse_blocks(text) or [])


async def load(client) -> list[dict[str, Any]]:
    """Règles enregistrées pour cette boîte (`[]` si aucune)."""
    rules, _ = await load_script_state(client)
    return rules


async def load_blocks(client) -> list[dict[str, Any]]:
    """Expéditeurs bloqués enregistrés pour cette boîte (`[]` si aucun)."""
    _, blocks = await load_script_state(client)
    return blocks


async def _write_script(
    client,
    rules: list[dict[str, Any]],
    blocks: list[dict[str, Any]],
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> None:
    """Écrit (ou retire) le script Sieve géré, en le laissant **actif**.

    Le script est retiré seulement quand règles **et** blocages sont vides.
    """
    scripts = await client.sieve_scripts()
    managed = next(
        (s for s in scripts if s.get("name") == RULES_NAME and s.get("isActive")),
        None,
    )
    if not rules and not blocks:
        if managed is not None:
            await client.delete_sieve_script(managed["id"])
        return
    script_text = build_script(rules, blocks, folder_names, role_names)
    if managed is not None:
        await client.update_sieve_script(managed["id"], script_text, name=RULES_NAME)
    else:
        await client.create_sieve_script(RULES_NAME, script_text)


async def save(
    client,
    rules: list[dict[str, Any]],
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> None:
    """Enregistre les règles en **préservant** les blocages existants."""
    _, blocks = await load_script_state(client)
    await _write_script(client, rules, blocks, folder_names, role_names)


async def save_blocks(
    client,
    blocks: list[dict[str, Any]],
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> None:
    """Enregistre les expéditeurs bloqués en **préservant** les règles."""
    rules, _ = await load_script_state(client)
    await _write_script(client, rules, blocks, folder_names, role_names)


async def preview(
    client,
    rules: list[dict[str, Any]],
    inbox_id: str,
    sample: int,
    folder_names: dict[str, str],
    role_names: dict[str, str],
) -> list[dict[str, Any]]:
    """Échantillon de messages **non modifiés** et règles qu'ils déclenchent.

    Aucune écriture : la prévisualisation lit les derniers messages de la
    réception et applique l'évaluateur en mémoire.
    """
    result = await client.email_query(
        {"inMailbox": inbox_id}, None, 0, sample,
        calculate_total=False, collapse_threads=False,
    )
    ids = result.get("ids") or []
    messages = await client.emails(ids, MESSAGE_PROPERTIES) if ids else {}
    sample_results = []
    for message_id in ids:
        message = messages.get(message_id)
        if message is None:
            continue
        matched = evaluate(message, rules)
        sample_results.append({
            "message_id": message_id,
            "thread_id": message.get("threadId"),
            "subject": message.get("subject") or "",
            "from": _display_address(_address_text(message.get("from"))),
            "matched_rule_ids": [rule["id"] for rule in matched],
            "actions": [
                action
                for rule in matched
                for action in action_summary(rule, folder_names, role_names)
            ],
        })
    return sample_results


async def apply(
    client,
    rules: list[dict[str, Any]],
    inbox_id: str,
    limit: int,
    folder_ids: dict[str, str],
    role_ids: dict[str, str],
) -> dict[str, int]:
    """Applique les règles aux messages **déjà reçus** (rétroactif, borné).

    Parcours des derniers messages de la réception, évaluation en mémoire puis
    `Email/set` groupé. `folder_ids`/`role_ids` associent l'identifiant de cible
    porté par les règles à l'identifiant JMAP réel de la boîte. Renvoie le bilan
    (`scanned`, `matched`, `applied`).
    """
    ids: list[str] = []
    while len(ids) < limit:
        want = min(200, limit - len(ids))
        result = await client.email_query(
            {"inMailbox": inbox_id}, None, len(ids), want,
            calculate_total=False, collapse_threads=False,
        )
        batch = result.get("ids") or []
        ids.extend(batch)
        if len(batch) < want:
            break
    if not ids:
        return {"scanned": 0, "matched": 0, "applied": 0}
    messages = await client.emails(ids, MESSAGE_PROPERTIES)
    updates: dict[str, dict[str, Any]] = {}
    matched = 0
    for message_id in ids:
        message = messages.get(message_id)
        if message is None:
            continue
        matched_rules = evaluate(message, rules)
        if not matched_rules:
            continue
        matched += 1
        patch = rule_patch(message, matched_rules, folder_ids, role_ids)
        if patch:
            updates[message_id] = patch
    applied = 0
    if updates:
        outcome = await client.patch_emails(updates)
        applied = sum(1 for kind in outcome.values() if kind is None)
    return {"scanned": len(ids), "matched": matched, "applied": applied}
