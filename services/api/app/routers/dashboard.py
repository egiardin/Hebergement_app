"""Section 6 — Dashboard hôtelier V1.

Deux routes, volontairement séparées :

- `GET /api/dashboard/summary` : lecture **protégée**. Le serveur calcule toutes
  les métriques (via `app/dashboard.py`) et applique le périmètre de l'hôtel.
- `POST /api/dashboard/collect` : collecte **publique**, appelée par le module de
  mesure embarqué dans un site hôtel. Elle rattache le site à son hôtel **côté
  serveur** (clé publique → organisation), valide les événements, borne le débit
  et ignore les réémissions.

Le Dashboard ne dépend **ni** de la messagerie, **ni** de Stalwart : cette section
n'importe que la base et `app/dashboard.py`.
"""
from datetime import datetime, timedelta, timezone
import logging
from typing import Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import access, dashboard
from ..config import DEFAULT_TIMEZONE, DASHBOARD_MAX_BATCH, DASHBOARD_RATE_PER_MINUTE
from ..db import PgRepo
from ..deps import get_repo, require_permission
from .analytics import resolve_domain

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_TEXT = 300  # borne défensive sur les champs texte collectés

# Le module de mesure s'exécute sur le **domaine de l'hôtel**, donc à une origine
# différente de l'API : on ouvre la seule route publique de collecte en CORS
# (`*`, sans identifiants — la route ne lit aucune donnée authentifiée).
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "600",
}


def _card(builder) -> dict:
    """Calcule une carte en isolant sa panne : une source en échec ne fait pas
    tomber les autres cartes. Le client affiche « Indisponible » sur celle-ci."""
    try:
        return {"status": "ok", **builder()}
    except Exception:  # noqa: BLE001 — panne partielle volontairement absorbée
        logger.exception("Carte du Dashboard indisponible")
        return {"status": "unavailable"}


def _source(loader):
    """Lecture **paresseuse et mémorisée** d'une source : le premier accès tente
    la lecture, les suivants réutilisent le résultat — ou rejouent l'échec. Une
    panne reste ainsi locale à sa source, sans être recalculée à chaque carte."""
    cache: dict = {}

    def read():
        if "value" in cache:
            return cache["value"]
        if "error" in cache:
            raise cache["error"]
        try:
            cache["value"] = loader()
        except Exception as exc:  # noqa: BLE001 — l'échec est rejoué à l'appelant
            cache["error"] = exc
            raise
        return cache["value"]

    return read


def _reset_connection(repo: PgRepo) -> None:
    """Après une lecture SQL en échec, remet la connexion partagée en état
    exploitable. Sous psycopg2 (autocommit désactivé), une requête en erreur
    **avorte la transaction** de la connexion : sans annulation, *toutes* les
    lectures suivantes échouent (« current transaction is aborted »), y compris
    celles d'une **autre** source. Le Dashboard lisant chaque source
    indépendamment, on annule la transaction fautive avant de propager l'erreur."""
    conn = getattr(repo, "conn", None)
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 — le rétablissement ne masque pas l'erreur d'origine
        logger.exception("Rétablissement de la connexion du Dashboard impossible")


def _read(repo: PgRepo, loader, *args):
    """Lecture SQL du Dashboard : isole son échec au niveau de la **connexion**
    (voir `_reset_connection`), puis propage l'erreur à l'appelant (la carte
    concernée passera « unavailable » sans masquer les autres sources)."""
    try:
        return loader(*args)
    except Exception:  # noqa: BLE001 — l'erreur est rejouée à l'appelant
        _reset_connection(repo)
        raise



def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Ramène un horodatage de base en UTC (les colonnes TIMESTAMPTZ sont déjà
    à fuseau, mais une valeur naïve est supposée UTC plutôt que de casser)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Lecture protégée
# ---------------------------------------------------------------------------
@router.get("/summary")
def summary(
    period: str = "7d",
    domain: str | None = None,
    user: dict = Depends(require_permission(access.DASHBOARD_READ)),
    repo: PgRepo = Depends(get_repo),
):
    """Résumé du Dashboard pour une période. Bornes calculées côté serveur."""
    if period not in dashboard.PERIODS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Période invalide : valeurs acceptées « 7d », « 1m », « 3m » "
                "ou « today »."
            ),
        )

    target = resolve_domain(user, domain)
    now = datetime.now(timezone.utc)
    window = dashboard.resolve_period(period, now, DEFAULT_TIMEZONE)

    # La source « audience » (site_events) est chargée **paresseusement** et une
    # seule fois ; sa panne éventuelle reste locale. La source « IA » (contenus
    # servis aux robots) est lue dans sa propre carte. Les deux sont donc isolées
    # dans les deux sens : la panne de l'une ne masque pas les cartes de l'autre.
    # Chaque lecture passe par `_read`, qui rétablit la connexion en cas d'échec
    # pour que la source suivante reste interrogeable (transaction non avortée).
    audience = _source(
        lambda: _read(repo, repo.list_site_events, target, window["start"], window["end"])
    )

    # Couverture de la période, signalée honnêtement au directeur :
    # - « none »    : aucune mesure n'a jamais été enregistrée (source à connecter) ;
    # - « partial »  : la mesure a commencé **après** le début de la période ;
    # - « full »     : toute la période est couverte.
    try:
        first_ts = _as_utc(_read(repo, repo.site_events_first_ts, target))
    except Exception:  # noqa: BLE001 — la couverture ne doit pas faire tomber les cartes
        logger.exception("Couverture du Dashboard indisponible")
        first_ts = None
    if first_ts is None:
        coverage = "none"
    elif first_ts > window["start"]:
        coverage = "partial"
    else:
        coverage = "full"
    # Comparaison possible seulement si la fenêtre précédente est entièrement
    # couverte. La journée en cours (« today ») est **partielle** : on ne la
    # compare pas à la veille complète (`live` écarte la comparaison).
    compare = (
        not window["live"]
        and first_ts is not None
        and first_ts <= window["previous"]["start"]
    )
    previous = _source(
        lambda: _read(
            repo,
            repo.list_site_events,
            target,
            window["previous"]["start"],
            window["previous"]["end"],
        )
        if compare
        else None
    )

    # Chaque carte est calculée en isolation : si une source tombe (ex. table des
    # bots indisponible), les cartes des autres sources restent lisibles.
    def _audience_card():
        # La série (courbe) réutilise les événements de la source « audience »
        # déjà chargée : aucune lecture de base supplémentaire. Elle porte sa
        # propre couverture (points avant la première mesure « non couverts »),
        # déduplique par point et conserve les totaux de la période. La
        # granularité suit la fenêtre : un point par **jour** sur les périodes
        # complètes, un point par **heure** sur la journée en cours (mode direct).
        data = dashboard.count_visits(audience(), previous())
        if window["granularity"] == "hour":
            data["series"] = dashboard.count_series_hours(audience(), window, first_ts)
        else:
            data["series"] = dashboard.count_series(audience(), window, first_ts)
        return data

    cards = {
        "visits": _card(_audience_card),
        "actions": _card(lambda: dashboard.count_actions(audience())),
        # `own_host = target` : une navigation interne n'est pas une provenance.
        "sources": _card(lambda: dashboard.count_sources(audience(), target)),
        "ai": _card(
            lambda: dashboard.count_ai(
                _read(repo, repo.list_bot_content_rows, target, window["start"], window["end"])
            )
        ),
    }

    hotel = user.get("org_name")
    if not hotel:
        org = _read(repo, repo.get_org_by_domain, target)
        hotel = (org or {}).get("name") or target

    return {
        "scope": {
            "role": user.get("role"),
            "org_id": user.get("org_id"),
            "hotel": hotel,
            "domain": target,
            "impersonating": bool(user.get("impersonating")),
        },
        "period": {
            "key": window["key"],
            "label": window["label"],
            "start": dashboard.iso(window["start"]),
            "end": dashboard.iso(window["end"]),
            "previous_start": dashboard.iso(window["previous"]["start"]),
            "previous_end": dashboard.iso(window["previous"]["end"]),
            "days": window["days"],
            "timezone": window["timezone"],
            "granularity": window["granularity"],
            "live": window["live"],
            "coverage": coverage,
            "compare": compare,
        },
        "cards": cards,
        "generated_at": dashboard.iso(now),
    }


# ---------------------------------------------------------------------------
# Collecte publique
# ---------------------------------------------------------------------------
class CollectEvent(BaseModel):
    """Un événement de session envoyé par le module de mesure d'un site."""

    site_key: str = Field(min_length=1, max_length=MAX_TEXT)
    session_id: str = Field(min_length=1, max_length=MAX_TEXT)
    event_type: Literal["pageview", "action"]
    action: Optional[Literal["form", "call", "book"]] = None
    path: str = Field(default="/", max_length=MAX_TEXT)
    referer: str = Field(default="", max_length=MAX_TEXT)
    utm_source: str = Field(default="", max_length=MAX_TEXT)
    utm_medium: str = Field(default="", max_length=MAX_TEXT)
    utm_campaign: str = Field(default="", max_length=MAX_TEXT)
    event_key: Optional[str] = Field(default=None, max_length=MAX_TEXT)
    occurred_at: Optional[datetime] = None


class CollectPayload(BaseModel):
    events: list[CollectEvent] = Field(min_length=1)


def _event_key(event: CollectEvent) -> str:
    """Clé d'idempotence : fournie par le site, sinon dérivée de l'événement."""
    if event.event_key:
        return event.event_key
    stamp = event.occurred_at.isoformat() if event.occurred_at else ""
    return "|".join(
        [event.session_id, event.event_type, event.action or "", event.path, stamp]
    )


def _origin_host(request: Request) -> Optional[str]:
    """Hôte de l'origine de la requête : en-tête `Origin`, à défaut `Referer`.
    `None` s'il est absent ou inexploitable (appel hors navigateur)."""
    raw = request.headers.get("origin") or request.headers.get("referer") or ""
    return (urlsplit(raw).hostname or "").lower() or None


def _origin_belongs_to(host: Optional[str], domain: str) -> bool:
    """L'origine du navigateur doit être le domaine du site de la clé — ou l'un
    de ses sous-domaines. Sans origine exploitable, on ne peut rien contrôler :
    on laisse passer (le rattachement reste fait **par la clé**, côté serveur)."""
    if host is None:
        return True
    domain = domain.lower()
    return host == domain or host.endswith("." + domain)


@router.options("/collect", status_code=status.HTTP_204_NO_CONTENT)
def collect_preflight():
    """Réponse au contrôle préalable CORS du module de mesure (origine de l'hôtel)."""
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=CORS_HEADERS)


@router.post("/collect", status_code=status.HTTP_202_ACCEPTED)
def collect(
    request: Request,
    payload: CollectPayload,
    response: Response,
    repo: PgRepo = Depends(get_repo),
):
    """Reçoit un lot d'événements d'un site hôtel (route publique)."""
    response.headers.update(CORS_HEADERS)
    if len(payload.events) > DASHBOARD_MAX_BATCH:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Lot trop volumineux : {DASHBOARD_MAX_BATCH} événements maximum.",
        )

    # Un lot ne concerne qu'**un seul** site : toutes les clés doivent être
    # identiques. Sinon un client pourrait glisser l'événement d'un autre hôtel
    # dans le lot et l'attribuer au site appelant — le rattachement est fait
    # **côté serveur** à partir de la clé, jamais fourni par le client.
    if len({event.site_key for event in payload.events}) > 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Un lot ne peut concerner qu'un seul site (clé de collecte hétérogène).",
        )

    site = repo.get_site_by_key(payload.events[0].site_key)
    if site is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Site inconnu : clé de collecte invalide.",
        )
    domain = site["domain"]

    # Le module s'exécute sur le domaine de l'hôtel : l'origine du navigateur doit
    # correspondre au site de la clé. Une page tierce (origine A) présentant la clé
    # d'un autre hôtel (B) est rejetée **avant toute écriture** : elle n'alimente
    # ni A, ni B. Un lot hétérogène reste, lui, refusé plus haut (422).
    if not _origin_belongs_to(_origin_host(request), domain):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Origine non autorisée pour cette clé de collecte.",
        )

    # Débit borné, sur l'horodatage **serveur** (insensible à l'heure du client).
    now = datetime.now(timezone.utc)
    recent = repo.count_site_events_since(domain, now - timedelta(minutes=1))
    if recent + len(payload.events) > DASHBOARD_RATE_PER_MINUTE:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Trop d'événements reçus ; réessaie plus tard.",
        )

    rows = []
    for event in payload.events:
        if event.event_type == "action" and event.action is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Une action doit préciser sa nature (form, call ou book).",
            )
        occurred = event.occurred_at
        if occurred is None:
            occurred = now
        elif occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=timezone.utc)
        elif occurred > now:
            occurred = now  # on refuse le futur (horloge client déréglée)
        rows.append(
            (
                domain,
                event.session_id,
                event.event_type,
                event.action if event.event_type == "action" else None,
                event.path or "/",
                event.referer or "",
                event.utm_source or "",
                event.utm_medium or "",
                event.utm_campaign or "",
                _event_key(event),
                occurred,
            )
        )

    inserted = repo.insert_site_events(rows)
    return {"accepted": inserted, "received": len(rows)}
