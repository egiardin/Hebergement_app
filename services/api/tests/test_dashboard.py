"""Tests — Section 6 : Dashboard hôtelier V1.

Deux niveaux :
- moteur pur (`app/dashboard.py`) : périodes, attribution, comptages, IA ;
- routeur (`/api/dashboard/*`) : collecte publique dédupliquée, résumé protégé,
  isolation par hôtel. Tout tourne hors réseau (`FakeRepo` + `TestClient`).
"""
from datetime import datetime, timedelta, timezone

from app import dashboard
from app.security import create_access_token

UTC = timezone.utc


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def _recent(days: int = 2, hours: int = 0) -> datetime:
    """Instant dans la période courante (la journée en cours n'est pas comptée :
    on se place à deux jours en arrière, largement dans la fenêtre 7 j)."""
    return datetime.now(UTC) - timedelta(days=days, hours=hours)


# ===========================================================================
# Moteur — périodes
# ===========================================================================
def test_resolve_period_windows_and_previous():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    week = dashboard.resolve_period("7d", now, "Europe/Paris")
    assert week["days"] == 7
    assert week["end"].isoformat().startswith("2026-12-10T00:00")
    assert week["start"].date().isoformat() == "2026-12-03"
    # Fenêtre précédente de même durée, contiguë à la fenêtre courante.
    assert week["previous"]["end"] == week["start"]
    assert (week["end"] - week["start"]) == (week["previous"]["end"] - week["previous"]["start"])

    month = dashboard.resolve_period("1m", now, "Europe/Paris")
    assert month["start"].date().isoformat() == "2026-11-10"

    quarter = dashboard.resolve_period("3m", now, "Europe/Paris")
    assert quarter["start"].date().isoformat() == "2026-09-10"


def test_resolve_period_clamps_month_end():
    # 31 mars − 1 mois = 28 février (année non bissextile).
    window = dashboard.resolve_period("1m", datetime(2026, 3, 31, 10, 0, tzinfo=UTC), "Europe/Paris")
    assert window["start"].date().isoformat() == "2026-02-28"


def test_resolve_period_falls_back_to_utc():
    window = dashboard.resolve_period("7d", datetime(2026, 12, 10, tzinfo=UTC), "")
    assert window["timezone"] == "UTC"
    assert str(window["start"].tzinfo) == "UTC"


def test_resolve_period_rejects_unknown():
    try:
        dashboard.resolve_period("2y", datetime.now(UTC), "Europe/Paris")
    except ValueError:
        return
    raise AssertionError("une période inconnue doit lever ValueError")


# ===========================================================================
# Moteur — provenance
# ===========================================================================
def test_channel_priority_campaign_beats_referer():
    # Publicité Instagram : le marquage payant prime sur le référent social.
    channel, _, paid = dashboard.classify_session_channel(
        {"utm_medium": "cpc", "utm_source": "instagram", "ref": "https://instagram.com/x"}
    )
    assert (channel, paid) == ("ads", True)


def test_google_profile_requires_specific_signal():
    # Carte/fiche Google : signal spécifique (maps).
    assert dashboard.classify_session_channel({"ref": "https://www.google.com/maps/place/x"})[0] == "google_profile"
    # Google générique sans signal : recherche organique, pas la fiche.
    assert dashboard.classify_session_channel({"ref": "https://www.google.com/search?q=hotel"})[0] == "search_engines"


def test_qr_and_direct_and_internal_navigation():
    assert dashboard.classify_session_channel({"utm_medium": "qr"})[0] == "offline"
    assert dashboard.classify_session_channel({})[0] == "direct"
    # Navigation interne : référent égal au site lui-même -> pas une provenance externe.
    assert (
        dashboard.classify_session_channel({"ref": "https://hotel-a.localhost/tarifs"}, "hotel-a.localhost")[0]
        == "direct"
    )


# ===========================================================================
# Moteur — comptages
# ===========================================================================
def _action(sid, action, key):
    return {"id": key, "session_id": sid, "event_type": "action", "action": action, "path": "/", "ts": key}


def test_count_actions_overlap_and_share():
    events = [
        {"id": 0, "session_id": "A", "event_type": "pageview", "path": "/", "ts": 0},
        _action("A", "book", 1),
        _action("A", "book", 2),
        _action("A", "call", 3),
        _action("B", "form", 4),
        {"id": 5, "session_id": "C", "event_type": "pageview", "path": "/chambres", "ts": 5},
    ]
    result = dashboard.count_actions(events)
    assert result["sessions"] == 3
    assert result["action_sessions"] == 2  # A et B
    assert result["share"] == round(2 / 3, 4)
    lines = {line["action"]: line["sessions"] for line in result["lines"]}
    assert lines == {"form": 1, "call": 1, "book": 1}
    assert result["overlap_note"]


def test_count_visits_top_pages_excludes_home():
    events = [
        {"id": 0, "session_id": "A", "event_type": "pageview", "path": "/", "ts": 0},
        {"id": 1, "session_id": "A", "event_type": "pageview", "path": "/chambres", "ts": 1},
        {"id": 2, "session_id": "B", "event_type": "pageview", "path": "/chambres", "ts": 2},
        {"id": 3, "session_id": "C", "event_type": "pageview", "path": "/spa", "ts": 3},
    ]
    result = dashboard.count_visits(events, prev_events=[{"session_id": "Z", "event_type": "pageview"}])
    assert result["sessions"] == 3
    assert result["top_pages"][0] == {"path": "/chambres", "sessions": 2}
    assert result["previous_sessions"] == 1
    assert result["delta"] == 2


def test_count_sources_total_equals_visits():
    events = [
        {"id": 0, "session_id": "A", "event_type": "pageview", "ref": "https://www.google.com/search", "ts": 0},
        {"id": 1, "session_id": "B", "event_type": "pageview", "utm_medium": "qr", "ts": 1},
        {"id": 2, "session_id": "B", "event_type": "action", "action": "call", "ts": 2},
        {"id": 3, "session_id": "C", "event_type": "pageview", "ts": 3},
    ]
    result = dashboard.count_sources(events, "hotel-a.localhost")
    assert result["total_sessions"] == 3
    assert sum(row["sessions"] for row in result["channels"]) == 3
    volumes = [row["sessions"] for row in result["channels"]]
    assert volumes == sorted(volumes, reverse=True)  # trié par volume décroissant
    offline = next(row for row in result["channels"] if row["channel"] == "offline")
    assert offline["action_sessions"] == 1


# ===========================================================================
# Moteur — services IA
# ===========================================================================
def test_count_ai_ranks_by_success_and_drops_technical():
    rows = [
        {"bot_name": "OpenAI Search", "bot_category": "search_bot", "path": "/tarifs", "requests": 10, "ok": 8},
        {"bot_name": "OpenAI Search", "bot_category": "search_bot", "path": "/robots.txt", "requests": 5, "ok": 5},
        {"bot_name": "GPTBot", "bot_category": "training_bot", "path": "/chambres", "requests": 4, "ok": 0},
        {"bot_name": "Perplexity", "bot_category": "search_bot", "path": "/spa", "requests": 3, "ok": 3},
    ]
    result = dashboard.count_ai(rows)

    assert [item["path"] for item in result["top_content"]] == ["/tarifs", "/spa"]
    services = {service["name"]: service for service in result["services"]}
    assert services["OpenAI Search"]["requests"] == 15
    assert services["OpenAI Search"]["category"] == "search"
    assert services["GPTBot"]["category"] == "training"


def test_is_technical_matches_assets_and_suffixes():
    assert dashboard.is_technical("/robots.txt")
    assert dashboard.is_technical("/assets/app.js")
    assert not dashboard.is_technical("/chambres")


# ===========================================================================
# Routeur — collecte publique
# ===========================================================================
def _event(session_id, event_type, action=None, path="/", key=None, **extra):
    payload = {
        "site_key": "site-1",
        "session_id": session_id,
        "event_type": event_type,
        "path": path,
        "event_key": key or f"{session_id}-{event_type}-{action or ''}-{path}",
        "occurred_at": _recent().isoformat(),
    }
    if action:
        payload["action"] = action
    payload.update(extra)
    return payload


def test_collect_is_idempotent_and_feeds_summary(client, client_user):
    events = [
        _event("A", "pageview", path="/"),
        _event("A", "action", action="book", key="A-book-1"),
        _event("A", "action", action="book", key="A-book-2"),
        _event("A", "action", action="call", key="A-call"),
        _event("B", "action", action="form"),
        _event("C", "pageview", path="/chambres"),
    ]
    first = client.post("/api/dashboard/collect", json={"events": events})
    assert first.status_code == 202
    assert first.json() == {"accepted": 6, "received": 6}

    summary = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert summary["cards"]["visits"]["sessions"] == 3
    assert summary["cards"]["actions"]["action_sessions"] == 2
    lines = {line["action"]: line["sessions"] for line in summary["cards"]["actions"]["lines"]}
    assert lines == {"form": 1, "call": 1, "book": 1}
    assert summary["scope"]["hotel"] == "Hôtel A"

    # Réémission du même lot : rien n'est recompté.
    again = client.post("/api/dashboard/collect", json={"events": events})
    assert again.json() == {"accepted": 0, "received": 6}
    stable = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert stable["cards"]["visits"]["sessions"] == 3
    assert stable["cards"]["actions"]["action_sessions"] == 2


def test_collect_validates_site_action_and_batch(client):
    bad_site = client.post(
        "/api/dashboard/collect",
        json={"events": [dict(_event("A", "pageview"), site_key="inconnu")]},
    )
    assert bad_site.status_code == 404

    no_action = client.post("/api/dashboard/collect", json={"events": [_event("A", "action")]})
    assert no_action.status_code == 422

    too_big = client.post(
        "/api/dashboard/collect",
        json={"events": [_event(f"S{i}", "pageview", key=f"k{i}") for i in range(60)]},
    )
    assert too_big.status_code == 413


def test_collect_rejects_mixed_site_keys(client):
    # Un lot qui mélange deux clés de collecte tenterait d'attribuer l'événement
    # d'un autre hôtel au site appelant. Le rattachement étant fait **côté
    # serveur** à partir de la clé, un lot hétérogène est rejeté (422).
    mixed = [
        _event("A", "pageview"),
        dict(_event("B", "pageview"), site_key="site-2"),
    ]
    resp = client.post("/api/dashboard/collect", json={"events": mixed})
    assert resp.status_code == 422


def test_collect_attaches_a_lone_event_to_the_key_site(client, admin_user, client_user):
    # Cas d'un **seul** événement : la garde « multi-sites » ne s'applique pas.
    # Le rattachement suit **la clé** : un événement portant la clé de l'hôtel B
    # est attribué à B (pas à A), et un `domain` glissé par le client est **ignoré**.
    # L'origine de la requête (ici celle du site B) doit, elle, correspondre au site.
    resp = client.post(
        "/api/dashboard/collect",
        json={
            "events": [
                dict(
                    _event("X", "pageview", key="b-lone"),
                    site_key="site-2",
                    domain="hotel-a.localhost",  # champ forgé : ignoré côté serveur
                )
            ]
        },
        headers={"Origin": "http://resto-b.localhost"},
    )
    assert resp.status_code == 202
    assert resp.json() == {"accepted": 1, "received": 1}

    # Rien n'a été attribué à l'hôtel A…
    a = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert a["cards"]["visits"]["sessions"] == 0

    # …mais bien à l'hôtel B, seul propriétaire de la clé employée.
    b = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost",
        headers=_header(admin_user),
    ).json()
    assert b["cards"]["visits"]["sessions"] == 1


def test_collect_rejects_event_key_from_a_foreign_origin(client, admin_user, client_user):
    # Depuis l'**origine du site A**, un lot à **un seul** événement portant la clé
    # de l'hôtel B est refusé côté serveur (403) **avant toute écriture** : ni A ni
    # B ne bougent. La garde « lot hétérogène » (422) est un contrôle distinct.
    before_a = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    before_b = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost", headers=_header(admin_user)
    ).json()

    resp = client.post(
        "/api/dashboard/collect",
        json={"events": [dict(_event("SPOOF", "pageview", key="spoof-lone"), site_key="site-2")]},
        headers={"Origin": "http://hotel-a.localhost"},
    )
    assert resp.status_code == 403

    after_a = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    after_b = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost", headers=_header(admin_user)
    ).json()
    assert after_a["cards"]["visits"]["sessions"] == before_a["cards"]["visits"]["sessions"] == 0
    assert after_b["cards"]["visits"]["sessions"] == before_b["cards"]["visits"]["sessions"] == 0


def test_collect_without_origin_falls_back_to_the_key(client, admin_user):
    # Sans en-tête d'origine (appel hors navigateur), on ne peut rien contrôler :
    # le rattachement reste fait par la clé — le site B est alimenté normalement.
    resp = client.post(
        "/api/dashboard/collect",
        json={"events": [dict(_event("Y", "pageview", key="b-no-origin"), site_key="site-2")]},
    )
    assert resp.status_code == 202
    b = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost",
        headers=_header(admin_user),
    ).json()
    assert b["cards"]["visits"]["sessions"] == 1


def test_collect_accepts_request_from_its_own_origin(client, client_user):
    # Le module s'exécute sur le domaine de l'hôtel : origine = domaine du site.
    resp = client.post(
        "/api/dashboard/collect",
        json={"events": [_event("OK", "pageview", key="own-origin")]},
        headers={"Origin": "http://hotel-a.localhost"},
    )
    assert resp.status_code == 202
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["cards"]["visits"]["sessions"] == 1


def test_audience_failure_does_not_break_the_ai_card(client, fake_repo, client_user):
    # Panne de la source « audience » (site_events) : les cartes visites / actions
    # / provenance passent « unavailable », mais la carte IA (bot_hits) **reste
    # lisible** — la panne d'une source ne masque pas l'autre.
    fake_repo.bot_rows.append(
        {"bot_name": "OpenAI", "bot_category": "search_bot", "path": "/tarifs", "requests": 5, "ok": 4}
    )

    def boom(*args, **kwargs):
        raise RuntimeError("site_events indisponible")

    fake_repo.list_site_events = boom
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["cards"]["visits"]["status"] == "unavailable"
    assert body["cards"]["actions"]["status"] == "unavailable"
    assert body["cards"]["sources"]["status"] == "unavailable"
    assert body["cards"]["ai"]["status"] == "ok"
    assert body["cards"]["ai"]["services"][0]["name"] == "OpenAI"


def test_ai_failure_does_not_break_the_audience_cards(client, fake_repo, client_user):
    # Sens inverse : la source « IA » (bot_hits) tombe. Les cartes d'audience
    # restent lisibles et exactes.
    client.post("/api/dashboard/collect", json={"events": [_event("A", "pageview")]})

    def boom(*args, **kwargs):
        raise RuntimeError("bot_hits indisponible")

    fake_repo.list_bot_content_rows = boom
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["cards"]["ai"]["status"] == "unavailable"
    assert body["cards"]["visits"]["status"] == "ok"
    assert body["cards"]["visits"]["sessions"] == 1
    assert body["cards"]["actions"]["status"] == "ok"
    assert body["cards"]["sources"]["status"] == "ok"


def test_coverage_read_failure_keeps_the_page_available(client, fake_repo, client_user):
    # Lecture de la **couverture** en panne : la page reste servie (200) et les
    # cartes indépendantes restent lisibles, plutôt qu'une erreur globale.
    fake_repo.bot_rows.append(
        {"bot_name": "GPTBot", "bot_category": "training_bot", "path": "/chambres", "requests": 2, "ok": 1}
    )

    def boom(*args, **kwargs):
        raise RuntimeError("couverture indisponible")

    fake_repo.site_events_first_ts = boom
    resp = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["period"]["coverage"] == "none"
    assert body["cards"]["ai"]["status"] == "ok"


def test_period_value_is_validated_server_side(client, client_user):
    resp = client.get("/api/dashboard/summary?period=2y", headers=_header(client_user))
    assert resp.status_code == 422


def test_summary_requires_authentication(client):
    assert client.get("/api/dashboard/summary").status_code == 401


# ===========================================================================
# Routeur — permissions et couverture
# ===========================================================================
def test_client_cannot_read_another_hotel(client, client_user):
    resp = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost",
        headers=_header(client_user),
    )
    assert resp.status_code == 403


def test_admin_without_selection_is_rejected_and_with_domain_is_ok(client, admin_user):
    assert client.get("/api/dashboard/summary?period=7d", headers=_header(admin_user)).status_code == 400
    resp = client.get(
        "/api/dashboard/summary?period=7d&domain=hotel-a.localhost",
        headers=_header(admin_user),
    )
    assert resp.status_code == 200
    assert resp.json()["scope"]["hotel"] == "Hôtel A"


def test_impersonating_admin_is_bounded_to_scoped_hotel(client, admin_user):
    # Un admin en impersonation garde « admin » comme rôle (lu en base), mais doit
    # être borné au domaine de l'organisation qu'il a ouverte : `?domain=` ne doit
    # pas lui ouvrir un autre hôtel.
    token = create_access_token(admin_user, org_id=2, impersonating=True)
    header = {"Authorization": f"Bearer {token}"}

    own = client.get("/api/dashboard/summary?period=7d", headers=header)
    assert own.status_code == 200
    assert own.json()["scope"]["hotel"] == "Resto B"
    assert own.json()["scope"]["impersonating"] is True

    other = client.get(
        "/api/dashboard/summary?period=7d&domain=hotel-a.localhost",
        headers=header,
    )
    assert other.status_code == 403


def test_period_coverage_and_comparison(client, fake_repo, client_user):
    # Historique couvrant les deux fenêtres (7 j + la précédente) : comparaison possible.
    old = datetime.now(UTC) - timedelta(days=20)
    fake_repo.site_events.append(
        {
            "id": 1,
            "domain": "hotel-a.localhost",
            "session_id": "OLD",
            "event_type": "pageview",
            "action": None,
            "path": "/",
            "referer": "",
            "utm_source": "",
            "utm_medium": "",
            "utm_campaign": "",
            "event_key": "old",
            "ts": old,
        }
    )
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["period"]["coverage"] == "full"
    assert body["period"]["compare"] is True
    assert "previous_sessions" in body["cards"]["visits"]


def test_partial_coverage_is_flagged(client, fake_repo, client_user):
    # La mesure a commencé il y a 3 jours : la fenêtre 7 j n'est pas couverte entièrement.
    fake_repo.site_events.append(
        {
            "id": 1,
            "domain": "hotel-a.localhost",
            "session_id": "RECENT",
            "event_type": "pageview",
            "action": None,
            "path": "/",
            "referer": "",
            "utm_source": "",
            "utm_medium": "",
            "utm_campaign": "",
            "event_key": "recent",
            "ts": _recent(days=3),
        }
    )
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["period"]["coverage"] == "partial"
    assert body["period"]["compare"] is False


def test_coverage_none_when_never_measured(client, client_user):
    # Aucune mesure n'a jamais été reçue : le Dashboard doit pouvoir l'annoncer
    # (« source à connecter ») plutôt que d'afficher un « 0 » trompeur.
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["period"]["coverage"] == "none"
    assert body["period"]["compare"] is False


# ===========================================================================
# Routeur — CORS de la collecte publique
# ===========================================================================
def test_collect_leaves_hotel_origin_through(client):
    # Le module de mesure s'exécute sur le domaine de l'hôtel : le contrôle
    # préalable et la réponse portent l'autorisation CORS.
    preflight = client.options("/api/dashboard/collect")
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "*"

    response = client.post("/api/dashboard/collect", json={"events": [_event("A", "pageview")]})
    assert response.status_code == 202
    assert response.headers["access-control-allow-origin"] == "*"
