"""Tests du parseur de recherche du webmail (module pur `mail_search`).

Ils couvrent la grammaire livrée, les bornes de dates, les opérateurs inconnus et
l'équivalence **texte ↔ formulaire** : la saisie libre et le formulaire avancé
doivent produire le même arbre, donc les mêmes critères et les mêmes identifiants.
Aucun accès réseau n'est requis.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services import mail_search
from app.services.mail_search import (
    Conjunction,
    Disjunction,
    Negation,
    SearchError,
    Term,
    UnknownTarget,
)


def resolve_with(mapping: dict[tuple[str, str], str]):
    """Résolveur simulé : associe `(genre, nom)` à un identifiant JMAP."""

    def resolve(kind: str, name: str) -> str:
        try:
            return mapping[(kind, name.casefold())]
        except KeyError:
            raise UnknownTarget(f"introuvable : {name}") from None

    return resolve


# --- Analyse de la saisie libre ----------------------------------------------

def test_free_text_is_a_single_text_term():
    assert mail_search.parse("facture") == Term("text", "facture")


def test_quoted_expression_stays_one_term():
    assert mail_search.parse('"devis 2026"') == Term("text", "devis 2026")


def test_accents_are_preserved():
    assert mail_search.parse("été") == Term("text", "été")
    assert mail_search.parse('"réponse à l\'hôtel"') == Term("text", "réponse à l'hôtel")


def test_field_with_quoted_value():
    assert mail_search.parse('subject:"devis 2026"') == Term("subject", "devis 2026")


def test_label_accepts_spaces_between_quotes():
    assert mail_search.parse('label:"Mes clients"') == Term("label", "Mes clients")


def test_unknown_operator_is_kept_as_free_text():
    """Comme Gmail : un opérateur inconnu ne fait pas échouer la recherche."""
    assert mail_search.parse("category:facture") == Term("text", "category:facture")
    assert mail_search.parse("is:peu-importe") == Term("text", "is:peu-importe")


def test_implicit_and_combines_terms():
    assert mail_search.parse("from:alice subject:devis") == Conjunction((
        Term("from", "alice"),
        Term("subject", "devis"),
    ))


def test_negation_prefix():
    assert mail_search.parse("-from:alice@ex.fr") == Negation(Term("from", "alice@ex.fr"))


def test_or_builds_a_disjunction():
    assert mail_search.parse("from:alice OR from:bob") == Disjunction((
        Term("from", "alice"),
        Term("from", "bob"),
    ))


def test_unterminated_quote_is_rejected():
    with pytest.raises(SearchError):
        mail_search.parse('"devis sans fin')


# --- Bornes de dates et fuseaux ----------------------------------------------

def test_date_only_is_interpreted_at_midnight_utc():
    assert mail_search.parse("after:2026-01-02") == Term("after", "2026-01-02T00:00:00Z")
    assert mail_search.parse("before:2026/01/02") == Term("before", "2026-01-02T00:00:00Z")


def test_offset_datetime_is_converted_to_utc():
    assert mail_search.parse("after:2026-01-02T03:04:05+02:00") == Term(
        "after", "2026-01-02T01:04:05Z"
    )


def test_invalid_date_is_rejected():
    with pytest.raises(SearchError):
        mail_search.parse("after:2026-13-40")
    with pytest.raises(SearchError):
        mail_search.parse("before:pas-une-date")


# --- Opérateur reconnu mais indisponible -------------------------------------

def test_filename_is_rejected_explicitly():
    """Stalwart 1.2.4 n'expose pas de filtre par nom de pièce jointe."""
    with pytest.raises(SearchError) as excinfo:
        mail_search.parse("filename:devis.pdf")
    assert "filename" in str(excinfo.value)


# --- Traduction en filtre JMAP -----------------------------------------------

def test_keywords_and_attachment_map_to_jmap():
    resolve = resolve_with({})
    assert mail_search.to_jmap(mail_search.parse("is:read"), resolve) == {"hasKeyword": "$seen"}
    assert mail_search.to_jmap(mail_search.parse("is:unread"), resolve) == {"notKeyword": "$seen"}
    assert mail_search.to_jmap(mail_search.parse("is:starred"), resolve) == {"hasKeyword": "$flagged"}
    assert mail_search.to_jmap(mail_search.parse("has:attachment"), resolve) == {"hasAttachment": True}


def test_in_anywhere_adds_no_condition():
    resolve = resolve_with({})
    assert mail_search.to_jmap(mail_search.parse("in:anywhere"), resolve) == {}


def test_in_and_label_resolve_to_a_mailbox():
    resolve = resolve_with({("in", "inbox"): "f-inbox", ("label", "mes clients"): "l-1"})
    assert mail_search.to_jmap(mail_search.parse("in:inbox"), resolve) == {"inMailbox": "f-inbox"}
    assert mail_search.to_jmap(
        mail_search.parse('label:"Mes clients"'), resolve
    ) == {"inMailbox": "l-1"}


def test_unknown_target_propagates():
    with pytest.raises(UnknownTarget):
        mail_search.to_jmap(mail_search.parse("label:absent"), resolve_with({}))


def test_negation_and_or_shape_the_jmap_operator():
    resolve = resolve_with({("in", "inbox"): "f-inbox"})
    node = mail_search.parse("subject:devis OR -in:inbox")
    assert mail_search.to_jmap(node, resolve) == {
        "operator": "OR",
        "conditions": [
            {"subject": "devis"},
            {"operator": "NOT", "conditions": [{"inMailbox": "f-inbox"}]},
        ],
    }


def test_date_bounds_map_inclusively_to_jmap():
    resolve = resolve_with({})
    assert mail_search.to_jmap(mail_search.parse("after:2026-01-02"), resolve) == {
        "after": "2026-01-02T00:00:00Z"
    }


# --- États étendus (T20) ------------------------------------------------------

def test_importance_and_state_keywords_map_to_jmap():
    resolve = resolve_with({})
    assert mail_search.to_jmap(mail_search.parse("is:important"), resolve) == {
        "hasKeyword": "$important"
    }
    assert mail_search.to_jmap(mail_search.parse("is:muted"), resolve) == {"hasKeyword": "$muted"}
    assert mail_search.to_jmap(mail_search.parse("is:snoozed"), resolve) == {"hasKeyword": "$snoozed"}


def test_in_snoozed_resolves_to_a_mailbox():
    resolve = resolve_with({("in", "snoozed"): "f-snoozed"})
    assert mail_search.to_jmap(mail_search.parse("in:snoozed"), resolve) == {"inMailbox": "f-snoozed"}


# --- Tailles (T20) ------------------------------------------------------------

def test_size_operators_map_to_jmap_bytes():
    resolve = resolve_with({})
    assert mail_search.to_jmap(mail_search.parse("larger:10M"), resolve) == {"minSize": 10485760}
    assert mail_search.to_jmap(mail_search.parse("size:1K"), resolve) == {"minSize": 1024}
    assert mail_search.to_jmap(mail_search.parse("smaller:2G"), resolve) == {"maxSize": 2 * 1024 ** 3}
    assert mail_search.to_jmap(mail_search.parse("larger:500"), resolve) == {"minSize": 500}


def test_invalid_size_is_rejected():
    with pytest.raises(SearchError):
        mail_search.parse("larger:gros")
    with pytest.raises(SearchError):
        mail_search.parse("smaller:1T")


# --- Bornes relatives (T20) ---------------------------------------------------

def test_relative_dates_map_to_absolute_bounds():
    resolve = resolve_with({})
    older = mail_search.to_jmap(mail_search.parse("older_than:1d"), resolve)
    newer = mail_search.to_jmap(mail_search.parse("newer_than:1d"), resolve)
    assert set(older) == {"before"}
    assert set(newer) == {"after"}
    form = "%Y-%m-%dT%H:%M:%SZ"
    when = datetime.strptime(older["before"], form).replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - when
    assert timedelta(hours=23) < delta < timedelta(hours=25)


def test_relative_unit_is_mandatory():
    with pytest.raises(SearchError):
        mail_search.parse("older_than:7")


# --- Équivalence saisie libre ↔ formulaire avancé ----------------------------

def test_form_and_typed_query_build_the_same_tree():
    fields = {
        "from": "alice@example.com",
        "subject": "devis 2026",
        "label": "Mes clients",
        "is": ["unread"],
        "has_attachment": True,
        "after": "2026-01-02",
    }
    typed = (
        'from:alice@example.com subject:"devis 2026" label:"Mes clients" '
        "after:2026-01-02 is:unread has:attachment"
    )
    assert mail_search.parse(mail_search.build_query(fields)) == mail_search.parse(typed)


def test_form_and_typed_query_agree_on_extended_criteria():
    """Les nouveaux critères (importance, tailles) suivent la même équivalence."""
    fields = {"is": ["important", "snoozed"], "larger": "1048576", "smaller": "5242880"}
    typed = "larger:1048576 smaller:5242880 is:important is:snoozed"
    assert mail_search.parse(mail_search.build_query(fields)) == mail_search.parse(typed)


def test_form_relative_bounds_are_emitted_in_order():
    """Les bornes relatives du formulaire suivent l'ordre canonique de la requête."""
    fields = {"larger": "1M", "older_than": "2y", "newer_than": "7d", "is": ["muted"]}
    assert mail_search.build_query(fields) == (
        "larger:1M older_than:2y newer_than:7d is:muted"
    )


def test_equivalent_entry_points_yield_the_same_jmap_filter():
    """Les deux entrées doivent viser exactement les mêmes messages."""
    fields = {"from": "alice@example.com", "is": ["starred"], "has_attachment": True}
    typed = "from:alice@example.com is:starred has:attachment"
    resolve = resolve_with({})

    from_form = mail_search.to_jmap(mail_search.parse(mail_search.build_query(fields)), resolve)
    from_text = mail_search.to_jmap(mail_search.parse(typed), resolve)
    assert from_form == from_text
