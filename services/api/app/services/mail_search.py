"""Parseur de recherche du webmail Pierre.

Une seule grammaire, partagée par la barre de recherche (saisie libre) et par le
formulaire avancé : les deux produisent les mêmes critères, donc les mêmes
identifiants de résultats. Le module est volontairement **pur** (aucun accès réseau
ni base de données) pour être testable isolément.

Première grammaire livrée :

- texte libre et « expression entre guillemets » ;
- `from:`, `to:`, `cc:`, `bcc:`, `subject:`, `body:` ;
- `label:` (nom de libellé, espaces admis entre guillemets) ;
- `in:` (`inbox`, `sent`, `drafts`, `trash`, `junk`/`spam`, `archive`, `snoozed`,
  `anywhere`) ;
- `is:read`, `is:unread`, `is:starred`, `is:important`, `is:muted`, `is:snoozed` ;
- `has:attachment` ;
- `after:`, `before:`, `older_than:`, `newer_than:` (dates absolues ou relatives) ;
- `larger:`, `smaller:`, `size:` (taille en octets, `K`/`M`/`G` binaires) ;
- négation `-terme` et opérateur `OR`.

`filename:` est **reconnu mais indisponible** : Stalwart 1.2.4 n'expose aucun filtre
par nom de pièce jointe (`unsupportedFilter`). La recherche est donc refusée
explicitement plutôt que de renvoyer un résultat inventé. Les autres opérateurs
officiels Gmail et leur prise en charge sont inventoriés dans `docs/MAIL.md` (§5.8).

Bornes et fuseaux : une date seule (`AAAA-MM-JJ` ou `AAAA/MM/JJ`) est interprétée à
`00:00:00` **UTC** ; une horodate explicite est convertie en UTC. La borne est
transmise telle quelle à JMAP (`after` inclusif, `before` exclusif, sémantique
RFC 8621), les messages étant datés en UTC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

_FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_DATE_ONLY = re.compile(r"(\d{4})[/-](\d{2})[/-](\d{2})")
_QUOTE_NEEDED = re.compile(r'\s|"')
_SIZE_VALUE = re.compile(r"(\d+)([KMG]?)", re.IGNORECASE)
_RELATIVE_VALUE = re.compile(r"(\d+)([dmy])", re.IGNORECASE)

# `in:` sans contrainte de dossier : la condition est vide (tout correspond).
IN_ANYWHERE = frozenset({"anywhere", "all", "tous", "partout"})

# Champs textuels acceptés : le filtre JMAP porte le même nom.
_TEXT_FIELDS = frozenset({"text", "from", "to", "cc", "bcc", "subject", "body"})
# `is:` → mot-clé JMAP. `unread` est une **négation** de `$seen`.
_IS_KEYWORDS = {
    "read": ("hasKeyword", "$seen"),
    "unread": ("notKeyword", "$seen"),
    "starred": ("hasKeyword", "$flagged"),
    "important": ("hasKeyword", "$important"),
    "muted": ("hasKeyword", "$muted"),
    "snoozed": ("hasKeyword", "$snoozed"),
}
_IS_VALUES = frozenset(_IS_KEYWORDS)
# Multiplicateurs binaires des tailles (`larger:10M`).
_SIZE_UNITS = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}
# Unités des bornes relatives (`older_than:2y`) — jours, mois (30 j), années (365 j).
_RELATIVE_UNITS = {"d": 1, "m": 30, "y": 365}

# Champs du formulaire avancé, dans l'ordre de la requête reconstruite.
FORM_FIELDS = ("from", "to", "cc", "subject", "label", "in")
FORM_INSTANTS = ("after", "before")
# Bornes de taille du formulaire (`larger` ⇒ minSize, `smaller` ⇒ maxSize).
FORM_SIZES = ("larger", "smaller")
# Bornes relatives du formulaire (`older_than`/`newer_than`, unité obligatoire).
FORM_RELATIVES = ("older_than", "newer_than")


class SearchError(Exception):
    """Requête invalide : le routeur la traduit en `422` avec ce message."""


class UnknownTarget(SearchError):
    """Dossier ou libellé introuvable (permet d'ignorer une boîte en vue unifiée)."""


@dataclass(frozen=True)
class Term:
    """Un critère élémentaire : un champ et sa valeur."""

    field: str
    value: str


@dataclass(frozen=True)
class Negation:
    child: "Node"


@dataclass(frozen=True)
class Conjunction:
    children: tuple["Node", ...]


@dataclass(frozen=True)
class Disjunction:
    children: tuple["Node", ...]


Node = Term | Negation | Conjunction | Disjunction


def parse(text: str) -> Node:
    """Analyse une requête texte en un arbre de critères.

    Une suite de termes est un `ET` implicite ; `OR` sépare les branches d'un `OU`.
    Un opérateur inconnu (`category:x`) est conservé comme **texte libre**, comme le
    fait Gmail, plutôt que de faire échouer la recherche.
    """
    groups: list[list[Node]] = [[]]
    for negative, field, value in _tokenize(text or ""):
        if field is None and not negative and value == "OR":
            groups.append([])
            continue
        node: Node = _term(field, value)
        if negative:
            node = Negation(node)
        groups[-1].append(node)

    branches = [_conjunction(group) for group in groups if group]
    if not branches:
        return Conjunction(())
    if len(branches) == 1:
        return branches[0]
    return Disjunction(tuple(branches))


def build_query(fields: dict[str, Any]) -> str:
    """Reconstruit la requête texte du formulaire avancé.

    Le formulaire cible exactement la grammaire de la saisie libre : `parse` de ce
    résultat et `parse` d'une requête équivalente tapée à la main donnent le même
    arbre, donc les mêmes identifiants.
    """
    parts: list[str] = []
    text = str(fields.get("text") or "").strip()
    if text:
        parts.append(_quote(text))
    for name in FORM_FIELDS:
        value = str(fields.get(name) or "").strip()
        if value:
            parts.append(f"{name}:{_quote(value)}")
    for name in FORM_INSTANTS:
        value = str(fields.get(name) or "").strip()
        if value:
            parts.append(f"{name}:{value}")
    for name in FORM_SIZES:
        value = str(fields.get(name) or "").strip()
        if value:
            parts.append(f"{name}:{value}")
    for name in FORM_RELATIVES:
        value = str(fields.get(name) or "").strip()
        if value:
            parts.append(f"{name}:{value}")
    state = fields.get("is")
    for item in [state] if isinstance(state, str) else (state or []):
        item = str(item or "").strip()
        if item:
            parts.append(f"is:{item}")
    if fields.get("has_attachment"):
        parts.append("has:attachment")
    return " ".join(parts)


def to_jmap(node: Node, resolve: Callable[[str, str], str]) -> dict[str, Any]:
    """Traduit l'arbre en filtre `Email/query`.

    `resolve(kind, name)` fournit l'identifiant JMAP d'un dossier (`in:`) ou d'un
    libellé (`label:`) ; il lève `UnknownTarget` si la cible n'existe pas dans la
    boîte interrogée.
    """
    if isinstance(node, Term):
        return _term_filter(node, resolve)
    if isinstance(node, Negation):
        return {"operator": "NOT", "conditions": [to_jmap(node.child, resolve)]}
    if isinstance(node, Conjunction):
        return _combine("AND", [to_jmap(child, resolve) for child in node.children])
    return _combine("OR", [to_jmap(child, resolve) for child in node.children])


def _conjunction(nodes: list[Node]) -> Node:
    return nodes[0] if len(nodes) == 1 else Conjunction(tuple(nodes))


def _term(field: str | None, value: str) -> Node:
    if field is None:
        return Term("text", value)
    if field == "filename":
        raise SearchError(
            "Le filtre « filename: » est indisponible : la recherche par nom de "
            "pièce jointe n’est pas prise en charge par le serveur de messagerie."
        )
    if field in _TEXT_FIELDS:
        return Term(field, value)
    if field in {"label", "in"}:
        if not value:
            raise SearchError(f"Le filtre « {field}: » attend une valeur.")
        return Term(field, value)
    if field == "is":
        key = value.casefold()
        return Term("is", key) if key in _IS_VALUES else Term("text", f"{field}:{value}")
    if field == "has":
        key = value.casefold()
        return Term("has", key) if key == "attachment" else Term("text", f"{field}:{value}")
    if field in {"after", "before"}:
        return Term(field, _instant(field, value))
    if field in {"larger", "size"}:
        # `size:` et `larger:` visent les messages plus grands (Gmail).
        return Term("minSize", _size(field, value))
    if field == "smaller":
        return Term("maxSize", _size(field, value))
    if field in {"older_than", "newer_than"}:
        # `older_than:` ⇒ reçu **avant** (maintenant − durée) ; `newer_than:` ⇒ après.
        bound = "before" if field == "older_than" else "after"
        return Term(bound, _relative(field, value))
    # Opérateur inconnu : conservé comme texte libre (comportement Gmail).
    return Term("text", f"{field}:{value}")


def _instant(field: str, value: str) -> str:
    raw = value.strip()
    date_only = _DATE_ONLY.fullmatch(raw)
    if date_only:
        year, month, day = (int(part) for part in date_only.groups())
        try:
            moment = datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError as exc:
            raise SearchError(f"La date de « {field}: » est invalide.") from exc
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SearchError(
            f"La date de « {field}: » est invalide (attendu AAAA-MM-JJ)."
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _size(field: str, value: str) -> str:
    """Taille en octets (`10`, `10K`, `1M`, `2G`), telle qu'attendue par JMAP."""
    match = _SIZE_VALUE.fullmatch(value.strip())
    if match is None:
        raise SearchError(
            f"La taille de « {field}: » est invalide (attendu un nombre, éventuellement suivi de K, M ou G)."
        )
    number, unit = match.groups()
    return str(int(number) * _SIZE_UNITS[unit.casefold()])


def _relative(field: str, value: str) -> str:
    """Borne relative (`older_than:1y`) convertie en date absolue UTC.

    L'unité est obligatoire : `d` (jours), `m` (mois, 30 jours), `y` (années, 365
    jours). L'horloge est lue ici, à l'instant de la recherche.
    """
    match = _RELATIVE_VALUE.fullmatch(value.strip())
    if match is None:
        raise SearchError(
            f"La durée de « {field}: » est invalide (attendu un nombre suivi de d, m ou y)."
        )
    number, unit = match.groups()
    moment = datetime.now(timezone.utc) - timedelta(days=int(number) * _RELATIVE_UNITS[unit.casefold()])
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _term_filter(term: Term, resolve: Callable[[str, str], str]) -> dict[str, Any]:
    field, value = term.field, term.value
    if field in _TEXT_FIELDS:
        return {field: value}
    if field == "is":
        operator, keyword = _IS_KEYWORDS[value]
        return {operator: keyword}
    if field == "has":
        return {"hasAttachment": True}
    if field in {"after", "before"}:
        return {field: value}
    if field in {"minSize", "maxSize"}:
        return {field: int(value)}
    if field == "in":
        if value.casefold() in IN_ANYWHERE:
            return {}
        return {"inMailbox": resolve("in", value)}
    if field == "label":
        return {"inMailbox": resolve("label", value)}
    return {"text": value}


def _combine(operator: str, conditions: list[dict[str, Any]]) -> dict[str, Any]:
    present = [condition for condition in conditions if condition]
    if not present:
        return {}
    if len(present) == 1:
        return present[0]
    return {"operator": operator, "conditions": present}


def _quote(value: str) -> str:
    return f'"{value}"' if _QUOTE_NEEDED.search(value) else value


def _tokenize(text: str) -> list[tuple[bool, str | None, str]]:
    """Découpe la requête en `(négation, champ, valeur)`.

    Les guillemets délimitent une valeur (avec `\\"` échappé) et peuvent suivre un
    champ (`subject:"devis 2026"`). Un `-` collé à un terme le nie.
    """
    tokens: list[tuple[bool, str | None, str]] = []
    index, length = 0, len(text)
    while index < length:
        if text[index].isspace():
            index += 1
            continue
        negative = False
        if text[index] == "-" and index + 1 < length and not text[index + 1].isspace():
            negative = True
            index += 1
        field: str | None = None
        cursor = index
        while cursor < length and text[cursor] not in ':"' and not text[cursor].isspace():
            cursor += 1
        if cursor < length and text[cursor] == ":" and _FIELD.fullmatch(text[index:cursor]):
            field = text[index:cursor].lower()
            index = cursor + 1
        if index < length and text[index] == '"':
            value, index = _quoted(text, index)
        else:
            cursor = index
            while cursor < length and not text[cursor].isspace():
                cursor += 1
            value, index = text[index:cursor], cursor
        if not value:
            if field is None and negative:
                tokens.append((False, None, "-"))
            continue
        tokens.append((negative, field, value))
    return tokens


def _quoted(text: str, index: int) -> tuple[str, int]:
    index += 1
    out: list[str] = []
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            out.append(text[index + 1])
            index += 2
            continue
        if char == '"':
            return "".join(out), index + 1
        out.append(char)
        index += 1
    raise SearchError("Une expression entre guillemets n’est pas fermée.")
