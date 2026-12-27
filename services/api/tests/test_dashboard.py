"""Tests — Section 6 : Dashboard hôtelier V1.

Deux niveaux :
- moteur pur (`app/dashboard.py`) : périodes, attribution, comptages, IA ;
- routeur (`/api/dashboard/*`) : collecte publique dédupliquée, résumé protégé,
  isolation par hôtel. Tout tourne hors réseau (`FakeRepo` + `TestClient`).
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import dashboard
from app.security import create_access_token

UTC = timezone.utc
PARIS = ZoneInfo("Europe/Paris")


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
        {"utm_medium": "cpc", "utm_source": "instagram", "referer": "https://instagram.com/x"}
    )
    assert (channel, paid) == ("ads", True)


def test_google_profile_requires_specific_signal():
    # Carte/fiche Google : signal spécifique (maps).
    assert dashboard.classify_session_channel({"referer": "https://www.google.com/maps/place/x"})[0] == "google_profile"
    # Google générique sans signal : recherche organique, pas la fiche.
    assert dashboard.classify_session_channel({"referer": "https://www.google.com/search?q=hotel"})[0] == "search_engines"


def test_qr_and_direct_and_internal_navigation():
    assert dashboard.classify_session_channel({"utm_medium": "qr"})[0] == "offline"
    assert dashboard.classify_session_channel({})[0] == "direct"
    # Navigation interne : référent égal au site lui-même -> pas une provenance externe.
    assert (
        dashboard.classify_session_channel({"referer": "https://hotel-a.localhost/tarifs"}, "hotel-a.localhost")[0]
        == "direct"
    )


def test_ai_provenance_recognises_explicit_hosts_and_sources():
    # Recette : ?utm_source=chatgpt.com&utm_medium=referral -> provenance IA.
    assert dashboard.classify_session_channel(
        {"utm_source": "chatgpt.com", "utm_medium": "referral"}
    )[0] == "ai"
    # Véritable nom d'hôte référent (y compris un sous-domaine `www.`).
    assert dashboard.classify_session_channel({"referer": "https://chatgpt.com/c/123"})[0] == "ai"
    assert dashboard.classify_session_channel({"referer": "https://claude.ai/chat/xyz"})[0] == "ai"
    assert dashboard.classify_session_channel({"referer": "https://www.perplexity.ai/search"})[0] == "ai"


def test_ai_provenance_excludes_lookalike_hosts():
    # `chatgpt.com` en sous-chaîne de l'URL, mais l'hôte réel n'est pas l'IA :
    # comparer la sous-chaîne incluerait ce domaine à tort.
    assert dashboard.classify_session_channel({"referer": "https://chatgpt.com.exemple.fr/x"})[0] != "ai"
    assert dashboard.classify_session_channel({"referer": "https://notchatgpt.com/x"})[0] != "ai"
    # `utm_source` inconnu : retombe sur « Accès direct ou origine inconnue ».
    assert dashboard.classify_session_channel({"utm_source": "exemple.fr"})[0] == "direct"


def test_ai_provenance_does_not_change_campaign_priority():
    # Une campagne déjà reconnue reste prioritaire sur la provenance IA.
    assert dashboard.classify_session_channel(
        {"utm_medium": "cpc", "utm_source": "chatgpt.com"}
    )[0] == "ads"
    assert dashboard.classify_session_channel(
        {"utm_medium": "email", "utm_source": "claude.ai"}
    )[0] == "email"
    # Un signal de campagne reconnu (fiche Google) prime sur la provenance IA.
    assert dashboard.classify_session_channel(
        {"utm_medium": "gmb", "utm_source": "chatgpt.com"}
    )[0] == "google_profile"


def test_ai_provenance_reads_real_hostname_with_explicit_port():
    # Numéro de port explicite : l'hôte réel reste `chatgpt.com` — on lit le nom
    # d'hôte par `urlsplit`, jamais la sous-chaîne de l'URL (qui porterait `:8443`).
    assert dashboard.classify_session_channel(
        {"referer": "https://chatgpt.com:8443/c/123"}
    )[0] == "ai"
    assert dashboard.classify_session_channel(
        {"referer": "https://claude.ai:443/chat/xyz"}
    )[0] == "ai"


def test_ai_provenance_ignores_host_name_in_fragment_and_query():
    # `chatgpt.com` n'apparaît que dans le **fragment** : l'hôte réel est un
    # domaine externe, donc **pas** de provenance IA (comparaison du nom d'hôte).
    assert dashboard.classify_session_channel(
        {"referer": "https://exemple.fr/#chatgpt.com"}
    )[0] != "ai"
    assert dashboard.classify_session_channel(
        {"referer": "https://blog.exemple.fr/redirect?to=chatgpt.com"}
    )[0] != "ai"


def test_invalid_referer_is_handled_without_server_error():
    # Référent invalide : aucune exception (pas d'erreur serveur) ; la visite
    # tombe sur « Accès direct ou origine inconnue ».
    assert dashboard.classify_session_channel({"referer": "http://[xyz]/"})[0] == "direct"
    assert dashboard.classify_session_channel({"referer": "http://[::1"})[0] == "direct"
    assert dashboard._host("http://[xyz]/") == ""


def test_hostname_parsing_keeps_campaign_priority_and_other_channels():
    # La lecture par `urlsplit` ne change ni la priorité des campagnes ni les
    # autres canaux de provenance.
    assert dashboard.classify_session_channel(
        {"utm_medium": "cpc", "utm_source": "chatgpt.com", "referer": "https://chatgpt.com:8443/x"}
    ) == ("ads", "chatgpt.com · cpc", True)
    assert dashboard.classify_session_channel({"referer": "https://www.google.com/maps/place/x"})[0] == "google_profile"
    assert dashboard.classify_session_channel({"referer": "https://www.google.com/search?q=hotel"})[0] == "search_engines"
    assert dashboard.classify_session_channel({"referer": "https://www.booking.com/hotel/fr/x"})[0] == "comparators"
    assert dashboard.classify_session_channel({"referer": "https://www.instagram.com/p/x"})[0] == "social"
    assert dashboard.classify_session_channel({"referer": "https://exemple.fr/x"})[0] == "partners"
    # Navigation interne : toujours « Accès direct ou origine inconnue ».
    assert dashboard.classify_session_channel(
        {"referer": "https://hotel-a.localhost:8443/tarifs"}, "hotel-a.localhost"
    )[0] == "direct"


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
        {"id": 0, "session_id": "A", "event_type": "pageview", "referer": "https://www.google.com/search", "ts": 0},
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


def test_count_sources_ai_line_counts_sessions_once_per_action_type():
    events = [
        # Entrée IA par utm_source : la session « AI1 » est attribuée à « ai ».
        {"id": 0, "session_id": "AI1", "event_type": "pageview",
         "utm_source": "chatgpt.com", "utm_medium": "referral", "ts": 0},
        {"id": 1, "session_id": "AI1", "event_type": "action", "action": "book", "ts": 1},
        {"id": 2, "session_id": "AI1", "event_type": "action", "action": "book", "ts": 2},
        {"id": 3, "session_id": "AI1", "event_type": "action", "action": "call", "ts": 3},
        # Entrée IA par référent réel (colonne `referer`).
        {"id": 4, "session_id": "AI2", "event_type": "pageview",
         "referer": "https://claude.ai/x", "ts": 4},
        {"id": 5, "session_id": "AI2", "event_type": "action", "action": "call", "ts": 5},
        # Session sans signal : hors ligne IA.
        {"id": 6, "session_id": "D", "event_type": "pageview", "ts": 6},
    ]
    result = dashboard.count_sources(events, "hotel-a.localhost")
    ai = next(row for row in result["channels"] if row["channel"] == "ai")
    assert result["total_sessions"] == 3
    assert ai["sessions"] == 2                       # AI1 + AI2, chacune une fois
    assert ai["action_sessions"] == 2                # AI1 (book+call) et AI2 (call)
    assert ai["actions_by_type"] == {"book": 1, "call": 2}
    # Les deux clics « Réserver » de AI1 ne comptent qu'une seule visite.
    assert sum(ai["actions_by_type"].values()) >= ai["action_sessions"]
    # Une autre ligne de provenance ne porte pas le détail IA.
    direct = next(row for row in result["channels"] if row["channel"] == "direct")
    assert "actions_by_type" not in direct


# ===========================================================================
# Moteur — série journalière (courbe de la carte A)
# ===========================================================================
def _paris(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=PARIS)


def test_count_series_dedupes_par_jour_et_garde_les_totaux():
    # Fenêtre 7 j : un point par jour, du 3 au 9 décembre 2026 (heure de Paris).
    window = dashboard.resolve_period("7d", datetime(2026, 12, 10, 12, 0, tzinfo=UTC), "Europe/Paris")
    events = [
        {"id": 1, "session_id": "S1", "event_type": "pageview", "path": "/", "ts": _paris(5)},
        {"id": 2, "session_id": "S1", "event_type": "action", "action": "call", "path": "/", "ts": _paris(5, 11)},
        # La même session revient le lendemain : une visite par jour, une seule au total.
        {"id": 3, "session_id": "S1", "event_type": "pageview", "path": "/chambres", "ts": _paris(6)},
        {"id": 4, "session_id": "S2", "event_type": "pageview", "path": "/", "ts": _paris(6)},
        {"id": 5, "session_id": "S2", "event_type": "action", "action": "book", "path": "/", "ts": _paris(6, 12)},
    ]
    # La mesure a démarré le 5 : les 3 et 4 décembre ne sont pas couverts.
    series = dashboard.count_series(events, window, first_ts=_paris(5, 9))

    assert len(series["points"]) == 7
    assert series["unit"] == "visites"
    by_day = {point["day"]: point for point in series["points"]}

    # Jours antérieurs à la première mesure : « non couverts », jamais zéro.
    for day in ("2026-12-03", "2026-12-04"):
        assert by_day[day]["covered"] is False
        assert by_day[day]["visits"] is None
        assert by_day[day]["action_visits"] is None

    assert by_day["2026-12-05"] == {
        "day": "2026-12-05", "covered": True, "visits": 1, "action_visits": 1
    }
    assert by_day["2026-12-06"] == {
        "day": "2026-12-06", "covered": True, "visits": 2, "action_visits": 1
    }
    # Jour couvert et sans activité observée : un vrai zéro (pas une absence).
    assert by_day["2026-12-07"]["covered"] is True
    assert by_day["2026-12-07"]["visits"] == 0
    assert by_day["2026-12-07"]["action_visits"] == 0

    # Totaux de la période dédupliqués (2 sessions), distincts de la somme des
    # points (S1 comptée le 5 et le 6 → 1 + 2 = 3).
    assert series["totals"] == {"visits": 2, "action_visits": 2}
    assert sum(point["visits"] for point in series["points"] if point["covered"]) == 3


def test_count_series_uses_hotel_timezone_for_the_day_boundary():
    window = dashboard.resolve_period("7d", datetime(2026, 12, 10, 12, 0, tzinfo=UTC), "Europe/Paris")
    # 2026-12-05T23:30Z = 06/12 00:30 à Paris → rattaché au 6, pas au 5.
    event = {
        "id": 1, "session_id": "S", "event_type": "pageview", "path": "/",
        "ts": datetime(2026, 12, 5, 23, 30, tzinfo=UTC),
    }
    series = dashboard.count_series([event], window, first_ts=datetime(2026, 12, 1, tzinfo=UTC))
    by_day = {point["day"]: point for point in series["points"]}
    assert by_day["2026-12-06"]["visits"] == 1
    assert by_day["2026-12-05"]["visits"] == 0


def test_count_series_marks_every_day_uncovered_without_measure():
    window = dashboard.resolve_period("7d", datetime(2026, 12, 10, 12, 0, tzinfo=UTC), "Europe/Paris")
    series = dashboard.count_series([], window, first_ts=None)
    assert all(point["covered"] is False and point["visits"] is None for point in series["points"])
    assert series["totals"] == {"visits": 0, "action_visits": 0}


# ===========================================================================
# Moteur — période « today » et série horaire (mode direct)
# ===========================================================================
def test_resolve_period_today_is_live_and_hourly():
    # « Aujourd'hui · en direct » : seule fenêtre **non terminée**, de 0 h à
    # maintenant, granularité horaire, comparaison écartée.
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    window = dashboard.resolve_period("today", now, "Europe/Paris")
    assert window["granularity"] == "hour"
    assert window["live"] is True
    assert window["days"] == 1
    assert window["start"].isoformat().startswith("2026-12-10T00:00")
    assert window["end"] == now.astimezone(PARIS)
    # Fenêtre précédente = la veille complète (0 h → 0 h), jamais comparée.
    assert window["previous"]["end"] == window["start"]
    assert window["previous"]["start"].isoformat().startswith("2026-12-09T00:00")


def test_count_series_hours_one_point_per_hour_from_midnight():
    window = dashboard.resolve_period("today", datetime(2026, 12, 10, 12, 0, tzinfo=UTC), "Europe/Paris")
    events = [
        {"id": 1, "session_id": "S1", "event_type": "pageview", "path": "/", "ts": _paris(10, 9)},
        {"id": 2, "session_id": "S1", "event_type": "action", "action": "call", "path": "/", "ts": _paris(10, 9)},
        {"id": 3, "session_id": "S2", "event_type": "pageview", "path": "/", "ts": _paris(10, 12)},
    ]
    # La mesure a démarré à 8 h : les heures d'avant ne sont pas couvertes.
    series = dashboard.count_series_hours(events, window, first_ts=_paris(10, 8))

    assert series["granularity"] == "hour"
    assert series["unit"] == "visites"
    # De 0 h à 13 h (heure courante incluse) : la courbe s'allonge au fil du jour.
    assert len(series["points"]) == 14
    by_hour = {point["hour"]: point for point in series["points"]}

    # Heure antérieure à la première mesure : non couverte, jamais zéro.
    assert by_hour["07:00"]["covered"] is False
    assert by_hour["07:00"]["visits"] is None
    assert by_hour["07:00"]["action_visits"] is None
    # Heure couverte sans activité : un vrai zéro.
    assert by_hour["08:00"]["covered"] is True
    assert by_hour["08:00"]["visits"] == 0
    assert by_hour["08:00"]["action_visits"] == 0
    # Une session qui agit deux fois dans la même heure : une visite, une action.
    assert by_hour["09:00"]["visits"] == 1
    assert by_hour["09:00"]["action_visits"] == 1
    assert by_hour["12:00"]["visits"] == 1
    assert by_hour["12:00"]["action_visits"] == 0

    # Totaux de la période dédupliqués, fournis à part.
    assert series["totals"] == {"visits": 2, "action_visits": 1}


def test_count_series_hours_marks_every_hour_uncovered_without_measure():
    window = dashboard.resolve_period("today", datetime(2026, 12, 10, 3, 0, tzinfo=UTC), "Europe/Paris")
    series = dashboard.count_series_hours([], window, first_ts=None)
    # 0 h → 4 h (heure courante incluse) : 5 points, tous non couverts.
    assert len(series["points"]) == 5
    assert all(point["covered"] is False and point["visits"] is None for point in series["points"])
    assert series["totals"] == {"visits": 0, "action_visits": 0}


def test_count_series_hours_skips_the_hour_skipped_in_spring():
    """Régression — passage à l'heure d'été (Europe/Paris).

    Le 29 mars 2026, 02 h n'existe pas (02 h → 03 h) : la journée réelle ne dure
    que **23 h**. Aucun créneau ne doit être créé pour l'heure sautée, et comme
    aucune heure murale n'est dupliquée, aucun libellé n'est suffixé.
    """
    window = dashboard.resolve_period("today", datetime(2026, 3, 29, 21, 0, tzinfo=UTC), "Europe/Paris")
    series = dashboard.count_series_hours([], window, first_ts=None)
    hours = [point["hour"] for point in series["points"]]

    assert len(hours) == 23               # 23 heures réelles, pas 24
    assert "02:00" not in hours           # l'heure sautée n'a aucun créneau
    assert hours[0] == "00:00" and hours[-1] == "23:00"
    # Jour de printemps : aucune heure murale n'est dupliquée, donc pas de suffixe.
    assert all("(" not in hour for hour in hours)


def test_count_series_hours_distinguishes_the_two_hours_repeated_in_autumn():
    """Régression — passage à l'heure d'hiver (Europe/Paris).

    Le 25 octobre 2026, 02 h a lieu **deux fois** (02 h UTC+2 puis 02 h UTC+1) :
    la journée réelle dure **25 h**. Les deux créneaux de 02 h existent et sont
    distingués par leur décalage horaire ; la déduplication du **total** de la
    journée reste faite sur les sessions distinctes.
    """
    window = dashboard.resolve_period("today", datetime(2026, 10, 25, 22, 0, tzinfo=UTC), "Europe/Paris")
    events = [
        # 02:30 UTC+2 (premier créneau de 02 h) et 02:30 UTC+1 (second).
        {"id": 1, "session_id": "S1", "event_type": "pageview", "path": "/",
         "ts": datetime(2026, 10, 25, 0, 30, tzinfo=UTC)},
        {"id": 2, "session_id": "S1", "event_type": "pageview", "path": "/",
         "ts": datetime(2026, 10, 25, 1, 30, tzinfo=UTC)},
    ]
    series = dashboard.count_series_hours(
        events, window, first_ts=datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
    )
    hours = [point["hour"] for point in series["points"]]

    assert len(hours) == 25                        # 25 heures réelles, pas 24
    assert hours.count("02:00 (UTC+2)") == 1       # premier 02 h
    assert hours.count("02:00 (UTC+1)") == 1       # second 02 h
    by_hour = {point["hour"]: point for point in series["points"]}
    # Les deux créneaux sont bien distincts : une visite dans chacun.
    assert by_hour["02:00 (UTC+2)"]["visits"] == 1
    assert by_hour["02:00 (UTC+1)"]["visits"] == 1
    # La même session comptée dans les deux créneaux reste **une** visite au total.
    assert series["totals"] == {"visits": 1, "action_visits": 0}


def test_count_series_hours_compares_coverage_in_absolute_time():
    """Régression — la couverture est comparée en **temps absolu**.

    Si la première mesure tombe à **02:10 UTC+1** (second 02 h), alors le créneau
    **02:00 UTC+2** (premier 02 h, une heure plus tôt en absolu) doit rester **non
    mesuré**, tandis que **02:00 UTC+1** est **couvert**. Une comparaison en heure
    murale marquerait à tort les deux créneaux comme couverts.
    """
    window = dashboard.resolve_period("today", datetime(2026, 10, 25, 22, 0, tzinfo=UTC), "Europe/Paris")
    # 02:10 UTC+1 = 01:10 UTC (deuxième occurrence de 02 h).
    series = dashboard.count_series_hours(
        [], window, first_ts=datetime(2026, 10, 25, 1, 10, tzinfo=UTC)
    )
    by_hour = {point["hour"]: point for point in series["points"]}

    assert by_hour["02:00 (UTC+2)"]["covered"] is False
    assert by_hour["02:00 (UTC+2)"]["visits"] is None
    assert by_hour["02:00 (UTC+1)"]["covered"] is True
    assert by_hour["02:00 (UTC+1)"]["visits"] == 0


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


def test_summary_exposes_the_daily_series(client, client_user):
    # La carte Visites porte la série journalière : un point par jour de la
    # période, et les totaux dédupliqués fournis à part.
    client.post(
        "/api/dashboard/collect",
        json={
            "events": [
                _event("A", "pageview"),
                _event("A", "action", action="call", key="A-call"),
            ]
        },
    )
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    series = body["cards"]["visits"]["series"]
    assert series["unit"] == "visites"
    assert len(series["points"]) == body["period"]["days"] == 7
    assert series["totals"] == {"visits": 1, "action_visits": 1}
    covered = [point for point in series["points"] if point["covered"]]
    assert sum(point["visits"] for point in covered) == 1
    assert sum(point["action_visits"] for point in covered) == 1


def test_summary_switches_to_the_hourly_live_series(client, client_user):
    # Mode « Aujourd'hui · en direct » : fenêtre de 0 h à maintenant, un point
    # par heure, comparaison avec la veille écartée (journée partielle).
    now = datetime.now(UTC)
    client.post(
        "/api/dashboard/collect",
        json={
            "events": [
                _event("A", "pageview", key="today-a", occurred_at=now.isoformat()),
                _event("A", "action", action="book", key="today-book", occurred_at=now.isoformat()),
            ]
        },
    )
    body = client.get("/api/dashboard/summary?period=today", headers=_header(client_user)).json()
    assert body["period"]["key"] == "today"
    assert body["period"]["granularity"] == "hour"
    assert body["period"]["live"] is True
    assert body["period"]["compare"] is False

    series = body["cards"]["visits"]["series"]
    assert series["granularity"] == "hour"
    assert all("hour" in point and "slot" in point for point in series["points"])
    assert series["totals"] == {"visits": 1, "action_visits": 1}
    covered = [point for point in series["points"] if point["covered"]]
    assert sum(point["visits"] for point in covered) == 1
    assert sum(point["action_visits"] for point in covered) == 1
    # La journée en cours ne se compare pas à la veille complète.
    assert "previous_sessions" not in body["cards"]["visits"]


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


def test_collect_ai_provenance_covers_referer_and_source_paths(client, admin_user, client_user):
    # Chemin réel **PostgreSQL** : le référent est stocké puis relu sous la colonne
    # `referer` (jamais `ref`). Une arrivée IA par référent doit donc être reconnue.
    client.post(
        "/api/dashboard/collect",
        json={
            "events": [
                _event("R1", "pageview", key="r1", referer="https://chatgpt.com/c/abc"),
                _event(
                    "R1", "action", action="book", key="r1-book",
                    referer="https://chatgpt.com/c/abc",
                ),
            ]
        },
    )
    # Recette : ?utm_source=chatgpt.com&utm_medium=referral, puis Réserver, Appeler,
    # Réserver (les deux clics « Réserver » ne comptent qu'une visite).
    client.post(
        "/api/dashboard/collect",
        json={
            "events": [
                _event("U1", "pageview", key="u1", utm_source="chatgpt.com", utm_medium="referral"),
                _event(
                    "U1", "action", action="book", key="u1-book",
                    utm_source="chatgpt.com", utm_medium="referral",
                ),
                _event(
                    "U1", "action", action="call", key="u1-call",
                    utm_source="chatgpt.com", utm_medium="referral",
                ),
                _event(
                    "U1", "action", action="book", key="u1-book-2",
                    utm_source="chatgpt.com", utm_medium="referral",
                ),
            ]
        },
    )
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    sources = body["cards"]["sources"]
    ai = next(row for row in sources["channels"] if row["channel"] == "ai")
    assert ai["sessions"] == 2
    assert ai["share"] == round(2 / sources["total_sessions"], 4)
    assert ai["action_sessions"] == 2
    assert ai["actions_by_type"] == {"book": 2, "call": 1}

    # Cloisonnement par hôtel : aucun événement de la recette n'est visible ailleurs.
    other = client.get(
        "/api/dashboard/summary?period=7d&domain=resto-b.localhost", headers=_header(admin_user)
    ).json()["cards"]["sources"]
    assert other["total_sessions"] == 0
    assert not any(row["sessions"] for row in other["channels"] if row["channel"] == "ai")


def test_bot_traffic_without_audience_is_not_ai_provenance(client, fake_repo, client_user):
    # Une requête robot (`bot_hits`) **sans** événement d'audience n'alimente que
    # la carte « Services IA » : la ligne de provenance IA reste vide et aucun
    # User-Agent n'est interprété pour deviner la provenance.
    fake_repo.bot_rows.append(
        {
            "bot_name": "ChatGPT-User", "bot_category": "search_bot",
            "path": "/tarifs", "requests": 4, "ok": 3,
        }
    )
    body = client.get("/api/dashboard/summary?period=7d", headers=_header(client_user)).json()
    assert body["cards"]["ai"]["status"] == "ok"
    assert body["cards"]["ai"]["services"][0]["name"] == "ChatGPT-User"
    sources = body["cards"]["sources"]
    assert sources["total_sessions"] == 0
    ai = next(row for row in sources["channels"] if row["channel"] == "ai")
    assert ai["sessions"] == 0
    assert ai["actions_by_type"] == {"book": 0, "call": 0}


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
