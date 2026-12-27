"""Dashboard hôtelier V1 — règles de comptage, périodes et attribution.

Ce module est **pur** : il ne touche ni la base ni le réseau. Il centralise les
règles métier (périodes, attribution d'une source par session, comptage des
visites/actions, classement des services IA) afin que le Dashboard **et** le
futur récapitulatif hebdomadaire réutilisent les mêmes résultats.

Conventions
-----------
- Une **visite** est une session : on compte des `session_id` distincts, jamais
  des événements. Une session qui déclenche deux actions reste **une** visite.
- Chaque session reçoit **une seule** source, décidée à son entrée (premier
  événement de la session) par priorité : marquage de campagne reconnu, puis
  référent externe reconnu, puis « Accès direct ou origine inconnue ».
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import urlsplit

PERIODS = ("7d", "1m", "3m", "today")
# La période « today » (« Aujourd'hui · en direct ») porte la **journée en cours**,
# de 0 h à maintenant : c'est la seule fenêtre non terminée, rafraîchie en direct.
LIVE_PERIOD = "today"
PERIOD_LABELS = {
    "7d": "7 derniers jours",
    "1m": "1 mois glissant",
    "3m": "3 mois glissants",
    "today": "Aujourd'hui",
}

# --- Canaux de provenance (ordre d'affichage souhaité, jamais l'ordre de tri) --
CHANNELS: list[tuple[str, str]] = [
    ("search_engines", "Moteurs de recherche"),
    ("ai", "Visites issues d'une IA"),
    ("google_profile", "Fiche Google et cartes"),
    ("comparators", "Comparateurs et sites de voyage"),
    ("social", "Réseaux sociaux et créateurs"),
    ("ads", "Publicités"),
    ("partners", "Sites partenaires et médias"),
    ("email", "E-mails et messageries"),
    ("offline", "Supports physiques"),
    ("direct", "Accès direct ou origine inconnue"),
]
CHANNEL_LABELS = dict(CHANNELS)

# --- Actions suivies (identifiants stables) -----------------------------------
# Le libellé décrit **exactement** le signal observé : pour le pilote, Appeler et
# Réserver s'arrêtent au clic (aucun retour du moteur de réservation n'est reçu).
ACTIONS: dict[str, dict[str, str]] = {
    "call": {
        "label": "Appeler",
        "measure": "clic sur le lien téléphonique",
    },
    "book": {
        "label": "Réserver",
        "measure": "clic vers le moteur de réservation",
    },
    "form": {
        "label": "Formulaire envoyé",
        "measure": "envoi confirmé par le serveur du formulaire",
    },
}
ACTION_IDS = tuple(ACTIONS)

# Chevauchement assumé : une session qui appelle **et** réserve compte une fois
# dans le total et une fois dans chacune des deux lignes. Le total n'est donc pas
# la somme des lignes.
ACTION_OVERLAP_NOTE = (
    "Une même visite peut cumuler plusieurs actions : elle compte une fois dans "
    "le total et une fois dans chaque ligne concernée. Le total est donc inférieur "
    "ou égal à la somme des lignes."
)

# --- Ressources techniques écartées du classement de contenus IA --------------
TECHNICAL_PATHS = {"/robots.txt", "/sitemap.xml", "/llms.txt", "/favicon.ico"}
TECHNICAL_SUFFIXES = (".css", ".js", ".map", ".png", ".jpg", ".jpeg", ".svg", ".ico", ".webp")

SEARCH_HOSTS = ("google.", "bing.", "duckduckgo.", "qwant.", "yahoo.", "ecosia.", "brave.")
MAPS_SIGNALS = ("maps.google.", "/maps", "google.com/maps", "hotels.google.", "google.com/travel")
COMPARATOR_HOSTS = (
    "booking.", "tripadvisor.", "expedia.", "trivago.", "kayak.", "hotels.com",
    "agoda.", "airbnb.", "opodo.", "lastminute.", "monsieurbokit.",
)
SOCIAL_HOSTS = (
    "instagram.", "facebook.", "fb.", "tiktok.", "youtube.", "youtu.be",
    "linkedin.", "twitter.", "x.com", "pinterest.", "threads.", "snapchat.",
)
PAID_MEDIUMS = {"cpc", "ppc", "paid", "paidsearch", "ads", "display", "cpm"}

# --- Provenance « Visites issues d'une IA » -----------------------------------
# Reconnaissance **explicite** (ChatGPT, Claude, Perplexity) : liste fermée
# d'hôtes référents et de valeurs `utm_source`. On compare le **véritable nom
# d'hôte** — jamais une sous-chaîne de l'URL — donc un domaine ressemblant comme
# `chatgpt.com.exemple.fr` n'est **pas** reconnu. Ces signaux sont évalués
# **après** les campagnes déjà reconnues : leur priorité reste inchangée.
AI_HOSTS = ("chatgpt.com", "chat.openai.com", "claude.ai", "perplexity.ai")
AI_SOURCES = {
    "chatgpt", "chatgpt.com", "chat.openai.com",
    "claude", "claude.ai",
    "perplexity", "perplexity.ai",
}
# Actions suivies pour la ligne IA : clic « Réserver » (moteur de réservation) et
# clic « Appeler » (téléphone). Une session compte **une fois par type**.
AI_ACTION_IDS = ("book", "call")


# ---------------------------------------------------------------------------
# Périodes
# ---------------------------------------------------------------------------
def _shift_months(value: date, months: int) -> date:
    """Décale une date de N mois en bornant le jour (31 janv. - 1 mois = 28/29 févr.)."""
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def resolve_period(period: str, now: datetime, tz_name: str) -> dict:
    """Bornes exactes d'une période, calculées dans le fuseau de l'hôtel.

    Les trois périodes **historiques** (`7d`, `1m`, `3m`) se terminent
    **aujourd'hui à minuit** (la journée en cours n'est pas comptée, elle n'est
    pas « complète ») : elles ne portent que des **journées complètes**, avec un
    point de série par **jour** (`granularity: "day"`). Les bornes de la fenêtre
    précédente de même durée sont fournies pour la comparaison.

    La période **`today`** (« Aujourd'hui · en direct ») est la seule fenêtre
    **non terminée** : elle va de 0 h (heure de l'hôtel) à **maintenant**, avec un
    point de série par **heure** (`granularity: "hour"`, `live: True`). Sa fenêtre
    précédente est la journée de la veille, mais la comparaison est **écartée**
    (une journée partielle ne se compare pas honnêtement à une journée complète).
    """
    if period not in PERIODS:
        raise ValueError(f"Période inconnue : {period}")

    tz = timezone.utc if not tz_name else _zone(tz_name)
    local_today = now.astimezone(tz).date()

    if period == LIVE_PERIOD:
        start = datetime.combine(local_today, datetime.min.time(), tzinfo=tz)
        end = now.astimezone(tz)
        return {
            "key": period,
            "label": PERIOD_LABELS[period],
            "start": start,
            "end": end,
            "previous": {"start": start - timedelta(days=1), "end": start},
            "days": 1,
            "timezone": tz_name or "UTC",
            "granularity": "hour",
            "live": True,
        }

    if period == "7d":
        start_day = local_today - timedelta(days=7)
    else:
        start_day = _shift_months(local_today, -1 if period == "1m" else -3)

    start = datetime.combine(start_day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(local_today, datetime.min.time(), tzinfo=tz)
    span = end - start
    prev_start = start - span

    return {
        "key": period,
        "label": PERIOD_LABELS[period],
        "start": start,
        "end": end,
        "previous": {"start": prev_start, "end": start},
        "days": span.days,
        "timezone": tz_name or "UTC",
        "granularity": "day",
        "live": False,
    }


def _zone(tz_name: str):
    from zoneinfo import ZoneInfo

    return ZoneInfo(tz_name)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Attribution de la provenance (une source par session)
# ---------------------------------------------------------------------------
def _host(referer: str) -> str:
    """Nom d'hôte « réel » d'un référent, lu par `urlsplit(...).hostname`.

    On lit le **véritable** nom d'hôte — minuscules, sans identifiants, sans
    **numéro de port** et **sans** le fragment (`#…`) : une URL comme
    `https://chatgpt.com:8443/c` rend donc `chatgpt.com`, jamais une sous-chaîne
    de l'URL entière. Un référent **invalide** (ex. `http://[xyz]`) ne doit **pas**
    faire échouer le serveur : on rend une chaîne vide, traitée comme « Accès
    direct ou origine inconnue ».
    """
    if not referer:
        return ""
    try:
        return urlsplit(referer).hostname or ""
    except ValueError:
        return ""


def classify_session_channel(event: dict, own_host: str = "") -> tuple[str, str, bool]:
    """Renvoie `(canal, détail, payant)` pour l'événement d'entrée d'une session.

    Priorité : marquage de campagne reconnu → référent externe reconnu →
    « Accès direct ou origine inconnue ». `own_host` est le domaine de l'hôtel :
    une navigation interne (référent égal au site lui-même) n'est **pas** une
    provenance externe, elle tombe en « Accès direct ou origine inconnue ».
    """
    source = (event.get("utm_source") or "").strip().lower()
    medium = (event.get("utm_medium") or "").strip().lower()
    campaign = (event.get("utm_campaign") or "").strip()
    detail_bits = [b for b in (source, medium, campaign) if b]
    detail = " · ".join(detail_bits)

    # 1. Marquage de campagne reconnu (prioritaire, c'est une intention déclarée).
    if medium in PAID_MEDIUMS:
        # Une publicité Instagram identifiée (utm_medium=cpc) tombe ici, pas en social.
        return "ads", detail or "campagne payante", True
    if medium in {"gmb", "hotel", "hotels", "maps", "business_profile"} or source in {
        "google_business", "google_hotels", "gmb",
    }:
        paid = "paid" in medium or medium == "hotels"
        return "google_profile", detail or "fiche Google", paid
    if medium in {"email", "newsletter", "mail"} or source in {"newsletter", "email", "mail"}:
        return "email", detail or "e-mail", False
    if medium in {"social", "social-media"} or source in {"instagram", "facebook", "tiktok", "linkedin"}:
        return "social", detail or "réseau social", False
    if medium in {"qr", "offline", "print", "affichage"} or source in {"qr", "flyer", "affiche"}:
        return "offline", detail or "support physique", False
    if medium in {"affiliate", "partner", "partenaire"} or source in {"partner", "partenaire"}:
        return "partners", detail or "partenaire", False
    if medium in {"organic", "seo"} or source in {"google", "bing", "qwant"}:
        return "search_engines", detail or "recherche organique", False
    # Provenance IA : reconnue **après** les campagnes ci-dessus (leur priorité
    # reste inchangée), sur une valeur `utm_source` explicite (`chatgpt.com`,
    # `claude.ai`, `perplexity.ai`…). Le signal reste un objet **du site** : aucun
    # User-Agent, aucune lecture de `bot_hits`.
    if source in AI_SOURCES:
        return "ai", detail or source, False
    if detail:
        # Marquage présent mais non reconnu : on retombe sur le référent externe.
        channel, ref_detail, paid = _classify_referer(event.get("referer") or "", own_host)
        return channel, detail if channel == "direct" else ref_detail, paid

    # 2. Référent externe reconnu.
    return _classify_referer(event.get("referer") or "", own_host)


def _is_ai_host(host: str) -> bool:
    """Vrai si `host` est un hôte IA reconnu — ou l'un de ses sous-domaines.

    La comparaison porte sur le **véritable nom d'hôte** (extrait du référent),
    jamais sur une sous-chaîne de l'URL : `chatgpt.com.exemple.fr` (host
    `chatgpt.com.exemple.fr`) n'est donc **pas** reconnu, contrairement à
    `www.perplexity.ai`.
    """
    return any(host == candidate or host.endswith("." + candidate) for candidate in AI_HOSTS)


def _classify_referer(referer: str, own_host: str = "") -> tuple[str, str, bool]:
    host = _host(referer)
    if not host:
        return "direct", "", False
    if own_host and (host == own_host or host.endswith("." + own_host)):
        # Navigation interne au site : ce n'est pas une provenance externe.
        return "direct", "", False
    if _is_ai_host(host):
        return "ai", host, False
    if any(signal in referer.lower() for signal in MAPS_SIGNALS):
        return "google_profile", host, False
    if any(host.startswith(prefix) or prefix in host for prefix in SEARCH_HOSTS):
        # Une arrivée de Google **sans signal spécifique** reste une recherche :
        # elle n'identifie pas la fiche Google.
        return "search_engines", host, False
    if any(prefix in host for prefix in COMPARATOR_HOSTS):
        return "comparators", host, False
    if any(prefix in host for prefix in SOCIAL_HOSTS):
        return "social", host, False
    return "partners", host, False


# ---------------------------------------------------------------------------
# Comptage
# ---------------------------------------------------------------------------
def _event_sort_key(event: dict) -> tuple:
    return (event.get("ts"), event.get("id") or 0)


def session_channels(events: Iterable[dict], own_host: str = "") -> dict[str, tuple[str, str, bool]]:
    """Source de chaque session, décidée à son **entrée** (premier événement)."""
    first: dict[str, dict] = {}
    for event in events:
        sid = event.get("session_id")
        if sid is None:
            continue
        current = first.get(sid)
        if current is None or _event_sort_key(event) < _event_sort_key(current):
            first[sid] = event
    return {sid: classify_session_channel(event, own_host) for sid, event in first.items()}


def count_visits(events: list[dict], prev_events: Optional[list[dict]] = None) -> dict:
    """Carte A — sessions mesurées et top 3 des pages **après l'accueil**."""
    sessions = {e["session_id"] for e in events if e.get("session_id")}
    per_page: dict[str, set[str]] = {}
    for event in events:
        if event.get("event_type") != "pageview" or not event.get("session_id"):
            continue
        path = _normalize_path(event.get("path") or "/")
        if path == "/":
            continue  # l'accueil n'entre pas dans le top des pages suivantes
        per_page.setdefault(path, set()).add(event["session_id"])

    top_pages = sorted(
        ({"path": path, "sessions": len(sids)} for path, sids in per_page.items()),
        key=lambda item: (-item["sessions"], item["path"]),
    )[:3]

    data: dict = {"sessions": len(sessions), "top_pages": top_pages}
    if prev_events is not None:
        previous = len({e["session_id"] for e in prev_events if e.get("session_id")})
        data["previous_sessions"] = previous
        data["delta"] = len(sessions) - previous
    return data


def count_actions(events: list[dict]) -> dict:
    """Carte B — sessions avec au moins une action, et détail par action."""
    action_sessions = {
        e["session_id"] for e in events if e.get("event_type") == "action" and e.get("session_id")
    }
    sessions = {e["session_id"] for e in events if e.get("session_id")}
    lines = []
    for action_id, meta in ACTIONS.items():
        sids = {
            e["session_id"]
            for e in events
            if e.get("action") == action_id and e.get("session_id")
        }
        lines.append(
            {
                "action": action_id,
                "label": meta["label"],
                "measure": meta["measure"],
                "sessions": len(sids),
            }
        )
    total = len(sessions)
    return {
        "action_sessions": len(action_sessions),
        "share": round(len(action_sessions) / total, 4) if total else 0.0,
        "sessions": total,
        "lines": lines,
        "overlap_note": ACTION_OVERLAP_NOTE,
    }


def count_sources(events: list[dict], own_host: str = "") -> dict:
    """Carte C — visites, part et visites avec action par canal (tri par volume).

    `paid_sessions` conserve le détail gratuit/payant lorsqu'un marquage le
    fournit (ex. Google Hotels `gmb`/`paid`, campagnes `cpc`). Le total des
    canaux est **toujours** égal au total des visites : chaque session reçoit
    une et une seule source.

    Le canal IA porte en plus `actions_by_type` (`book`, `call`) : le nombre de
    sessions de ce canal ayant cliqué vers le moteur de réservation ou le
    téléphone. Une session compte **une fois** par type, quel que soit le nombre
    de clics — deux clics « Réserver » n'ajoutent qu'une visite.
    """
    channels = session_channels(events, own_host)
    per_channel: dict[str, dict[str, int]] = {
        key: {"sessions": 0, "action_sessions": 0, "paid_sessions": 0} for key, _ in CHANNELS
    }
    hot_sessions = {e["session_id"] for e in events if e.get("event_type") == "action"}
    # Sessions distinctes par type d'action suivi (book/call) : comptage « une
    # fois par type », indépendant du nombre de clics.
    action_sessions_by_type: dict[str, set[str]] = {action_id: set() for action_id in AI_ACTION_IDS}
    for event in events:
        action_id = event.get("action")
        if (
            event.get("event_type") == "action"
            and action_id in action_sessions_by_type
            and event.get("session_id")
        ):
            action_sessions_by_type[action_id].add(event["session_id"])

    ai_sessions: set[str] = set()
    for sid, (channel, _detail, paid) in channels.items():
        per_channel.setdefault(channel, {"sessions": 0, "action_sessions": 0, "paid_sessions": 0})
        per_channel[channel]["sessions"] += 1
        if paid:
            per_channel[channel]["paid_sessions"] += 1
        if sid in hot_sessions:
            per_channel[channel]["action_sessions"] += 1
        if channel == "ai":
            ai_sessions.add(sid)

    total = sum(item["sessions"] for item in per_channel.values())
    rows = [
        {
            "channel": key,
            "label": CHANNEL_LABELS.get(key, key),
            "sessions": per_channel[key]["sessions"],
            "share": round(per_channel[key]["sessions"] / total, 4) if total else 0.0,
            "action_sessions": per_channel[key]["action_sessions"],
            "paid_sessions": per_channel[key]["paid_sessions"],
        }
        for key, _ in CHANNELS
    ]
    for row in rows:
        if row["channel"] == "ai":
            # « avec action » de la ligne IA = sessions ayant cliqué « Réserver »
            # **ou** « Appeler » (une session qui fait les deux compte une fois).
            row["actions_by_type"] = {
                action_id: len(ai_sessions & action_sessions_by_type[action_id])
                for action_id in AI_ACTION_IDS
            }
            row["action_sessions"] = len(
                ai_sessions
                & (action_sessions_by_type["book"] | action_sessions_by_type["call"])
            )
    rows.sort(key=lambda item: (-item["sessions"], item["label"]))
    return {"total_sessions": total, "channels": rows}


def count_series(events: list[dict], window: dict, first_ts: Optional[datetime] = None) -> dict:
    """Carte A (courbe) — un point par jour, deux séries « visites » et
    « visites avec action ».

    Les bornes et le fuseau viennent du `window` déjà résolu côté serveur : il y
    a **exactement un point par jour calendaire** de la période, dans le fuseau
    de l'hôtel. Les `session_id` sont **dédupliqués au niveau de chaque jour** ;
    une session à cheval sur deux jours compte donc une fois par jour, mais une
    seule fois dans les **totaux de la période** (fournis à part, jamais la somme
    des points).

    Un jour **antérieur à la première mesure observée** (`first_ts`) est marqué
    `covered: False` et porte des valeurs `null` : la mesure ne couvrait pas
    encore ce jour. Un jour **couvert et sans activité observée** porte `0` — un
    zéro mesuré ne se confond pas avec une absence de mesure.
    """
    zone = window["start"].tzinfo or timezone.utc
    days = [window["start"] + timedelta(days=offset) for offset in range(window["days"])]
    index_by_day = {day.date().isoformat(): i for i, day in enumerate(days)}
    visits: list[set[str]] = [set() for _ in days]
    action_visits: list[set[str]] = [set() for _ in days]

    for event in events:
        session_id = event.get("session_id")
        ts = event.get("ts")
        if not session_id or ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        index = index_by_day.get(ts.astimezone(zone).date().isoformat())
        if index is None:
            continue  # hors fenêtre : la borne est exclusive côté lecture
        visits[index].add(session_id)
        if event.get("event_type") == "action":
            action_visits[index].add(session_id)

    if first_ts is None:
        covered_from = None
    else:
        if first_ts.tzinfo is None:
            first_ts = first_ts.replace(tzinfo=timezone.utc)
        covered_from = first_ts.astimezone(zone).date()

    points = []
    for i, day in enumerate(days):
        covered = covered_from is not None and day.date() >= covered_from
        points.append(
            {
                "day": day.date().isoformat(),
                "covered": covered,
                "visits": len(visits[i]) if covered else None,
                "action_visits": len(action_visits[i]) if covered else None,
            }
        )

    return {
        "unit": "visites",
        "granularity": "day",
        "totals": _series_totals(events),
        "points": points,
    }


def _series_totals(events: list[dict]) -> dict:
    """Totaux de la période, **dédupliqués** : une session compte une fois, quel
    que soit le nombre de jours ou d'heures sur lesquels elle apparaît."""
    return {
        "visits": len({e["session_id"] for e in events if e.get("session_id")}),
        "action_visits": len(
            {
                e["session_id"]
                for e in events
                if e.get("event_type") == "action" and e.get("session_id")
            }
        ),
    }


def _utc_offset_label(delta: timedelta) -> str:
    """Décalage horaire lisible d'un créneau : « UTC+2 », « UTC+5:30 », « UTC-4 »."""
    total_minutes = int(delta.total_seconds()) // 60
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"UTC{sign}{hours}" + (f":{minutes:02d}" if minutes else "")


def count_series_hours(events: list[dict], window: dict, first_ts: Optional[datetime] = None) -> dict:
    """Carte A (courbe) en mode **« Aujourd'hui · en direct »** — un point par
    **heure**, de 0 h à l'heure courante (`window["end"]`).

    Mêmes règles de comptage que la série journalière (sessions **dédupliquées**
    par heure ; totaux de la période fournis à part) : seule la **granularité**
    change. Une heure **antérieure à la première mesure observée** est
    `covered: False` avec des valeurs `null` (non mesurée) ; une heure **couverte
    sans activité** porte `0`. La courbe s'**allonge** au fil de la journée : le
    nombre de points suit l'heure courante.

    Les créneaux suivent le temps **réellement écoulé** (arithmétique en UTC), et
    non l'heure murale : au **passage à l'heure d'été**, l'heure sautée (02 h → 03 h
    au printemps) n'a donc **aucun créneau** ; au **passage à l'heure d'hiver**,
    les **deux** créneaux de 02 h existent et sont distingués par leur décalage
    horaire (« 02:00 (UTC+2) » puis « 02:00 (UTC+1) »). La déduplication reste
    faite par créneau, et le **total de la journée** dédupliqué à part.
    """
    zone = window["start"].tzinfo or timezone.utc
    start_utc = window["start"].astimezone(timezone.utc)
    end_utc = window["end"].astimezone(timezone.utc)
    # Nombre d'heures écoulées depuis 0 h, heure courante **incluse** (en absolu :
    # une journée de changement d'heure fait 23 ou 25 heures réelles).
    elapsed = int((end_utc - start_utc).total_seconds() // 3600)
    slots = [start_utc + timedelta(hours=offset) for offset in range(elapsed + 1)]

    hour_delta = timedelta(hours=1)
    visits: list[set[str]] = [set() for _ in slots]
    action_visits: list[set[str]] = [set() for _ in slots]

    for event in events:
        session_id = event.get("session_id")
        ts = event.get("ts")
        if not session_id or ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        # Index par **instant absolu** : les deux créneaux de 02 h du passage à
        # l'heure d'hiver (décalages différents) restent bien distincts.
        index = (ts.astimezone(timezone.utc) - start_utc) // hour_delta
        if not 0 <= index <= elapsed:
            continue
        visits[index].add(session_id)
        if event.get("event_type") == "action":
            action_visits[index].add(session_id)

    # Couverture à l'**heure** près, comparée en **temps absolu** : une heure
    # entamée avant la première mesure reste non couverte, les suivantes sont
    # mesurées. Au passage à l'heure d'hiver, les deux créneaux de 02 h portent
    # des décalages différents : abaisser la première mesure à l'heure pleine en
    # **UTC** (et non en heure murale) distingue correctement celui qui est couvert.
    coverage_from_utc = None
    if first_ts is not None:
        if first_ts.tzinfo is None:
            first_ts = first_ts.replace(tzinfo=timezone.utc)
        coverage_from_utc = first_ts.astimezone(timezone.utc).replace(
            minute=0, second=0, microsecond=0
        )

    local_times = [slot.astimezone(zone) for slot in slots]
    labels = [local.strftime("%H:00") for local in local_times]
    duplicated = {label for label in labels if labels.count(label) > 1}

    points = []
    for i, local in enumerate(local_times):
        hour = labels[i]
        if hour in duplicated:
            # Deux créneaux à la même heure murale (passage à l'heure d'hiver) :
            # on les distingue par leur décalage horaire.
            hour = f"{hour} ({_utc_offset_label(local.utcoffset())})"
        covered = coverage_from_utc is not None and slots[i] >= coverage_from_utc
        points.append(
            {
                "hour": hour,
                "slot": local.isoformat(),
                "covered": covered,
                "visits": len(visits[i]) if covered else None,
                "action_visits": len(action_visits[i]) if covered else None,
            }
        )

    return {
        "unit": "visites",
        "granularity": "hour",
        "totals": _series_totals(events),
        "points": points,
    }


def _normalize_path(path: str) -> str:
    cleaned = path.split("?", 1)[0].split("#", 1)[0]
    return cleaned or "/"


def is_technical(path: str) -> bool:
    path = _normalize_path(path).lower()
    return path in TECHNICAL_PATHS or path.endswith(TECHNICAL_SUFFIXES)


def _ai_category(bot_name: str, bot_category: str) -> str:
    """Classe par signature : recherche, accès utilisateur, entraînement."""
    name = (bot_name or "").lower()
    if "user" in name:
        return "user"
    if "search" in name:
        return "search"
    if bot_category == "training_bot":
        return "training"
    return "search" if bot_category == "search_bot" else "training"


AI_CATEGORY_LABELS = {
    "search": "recherche",
    "user": "accès utilisateur",
    "training": "entraînement",
}


def count_ai(rows: list[dict]) -> dict:
    """Carte D — services IA observés et top 3 des contenus demandés (réponse réussie).

    `rows` : `[{bot_name, bot_category, path, requests, ok}]`.
    """
    services: dict[str, dict] = {}
    content: dict[str, dict] = {}
    for row in rows:
        name = row.get("bot_name") or "Inconnu"
        category = _ai_category(name, row.get("bot_category") or "")
        service = services.setdefault(
            name, {"name": name, "category": category, "requests": 0}
        )
        service["requests"] += int(row.get("requests") or 0)

        path = _normalize_path(row.get("path") or "/")
        if is_technical(path):
            continue  # les ressources techniques ne classent pas les contenus
        entry = content.setdefault(path, {"path": path, "requests": 0, "ok": 0, "services": set()})
        entry["requests"] += int(row.get("requests") or 0)
        entry["ok"] += int(row.get("ok") or 0)
        entry["services"].add(name)

    top_content = sorted(
        (
            {
                "path": entry["path"],
                "requests": entry["requests"],
                "ok": entry["ok"],
                "services": sorted(entry["services"]),
            }
            for entry in content.values()
            if entry["ok"] > 0
        ),
        key=lambda item: (-item["ok"], item["path"]),
    )[:3]

    return {
        "services": sorted(
            (
                {**service, "category_label": AI_CATEGORY_LABELS[service["category"]]}
                for service in services.values()
            ),
            key=lambda item: (-item["requests"], item["name"]),
        ),
        "top_content": top_content,
        "category_labels": AI_CATEGORY_LABELS,
    }
