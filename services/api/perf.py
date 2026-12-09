"""Harnais de performance de la messagerie (T21 — tranche B).

Mesure, **sur une pile réelle** (`docker compose up -d` + corpus chargé), quatre
opérations du webmail et compare les latences à un **budget reproductible** :

- `premier_affichage` : `GET /mail/threads` (page 1 de la Réception) — données qui
  conditionnent le premier écran ;
- `recherche` : `GET /mail/threads?...&q=…` ;
- `ouverture_fil` : `GET /mail/threads/{id}` du premier fil listé ;
- `navigation` : `GET /mail/threads?...&page=2` (pagination serveur).

Pour chaque opération, on rapporte **p50 / p95** (ms) et on vérifie deux invariants
exigés par le cahier :

- **pagination serveur / absence d'appel par ligne** : une page de 30 lignes ne
  déclenche **qu'un seul** appel API (compté côté client) ;
- **coût JMAP borné** : le nombre d'appels JMAP par page reste sous un plafond
  (compté dans les journaux de l'API, cf. journalisation T21-A) — best effort.

Le harnais est **opt-in** et ne participe pas à `./scripts/verify.sh` : il exige la
pile démarrée et un corpus volumineux (`./scripts/perf.sh --seed`).

    ./scripts/perf.sh                 # mesure sur le corpus courant
    ./scripts/perf.sh --seed 10000    # injecte 10 000 messages puis mesure
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
BUDGET_PATH = Path(__file__).with_name("perf_budget.json")

DEFAULT_API_URL = os.environ.get("MAIL_PERF_API_URL", "http://localhost:8001")
DEFAULT_EMAIL = os.environ.get("MAIL_PERF_EMAIL", "direction@hotel-a.localhost")
DEFAULT_PASSWORD = os.environ.get("MAIL_PERF_PASSWORD", "hotel1234")
DEFAULT_MAILBOX = os.environ.get("MAIL_PERF_MAILBOX", "contact@hotel-a.localhost")
DEFAULT_QUERY = os.environ.get("MAIL_PERF_QUERY", "Lot")
PAGE_LIMIT = 30


class PerfError(RuntimeError):
    """Échec de mesure (pile absente, identifiants invalides, budget dépassé)."""


class PerfBusy(RuntimeError):
    """Réponse 503 (serveur de messagerie temporairement occupé, `rateLimit`).

    Stalwart étrangle un harnais qui enchaîne trop vite les écritures de session :
    l'itération est alors **rejouée hors échantillon** (voir `measure`), pour ne pas
    mesurer la limite de débit au lieu de la latence de l'opération.
    """


@dataclass
class Counter:
    """Compteur d'appels HTTP émis par le client (injecté en `event_hooks`)."""

    calls: int = 0

    async def hook(self, _request: httpx.Request) -> None:
        self.calls += 1

    def reset(self) -> None:
        self.calls = 0


@dataclass
class Measurement:
    name: str
    samples: list[float] = field(default_factory=list)
    api_calls: int = 0
    retries: int = 0

    @property
    def p50(self) -> float:
        return percentile(self.samples, 50)

    @property
    def p95(self) -> float:
        return percentile(self.samples, 95)

    @property
    def p99(self) -> float:
        return percentile(self.samples, 99)

    @property
    def worst(self) -> float:
        return max(self.samples) if self.samples else 0.0


def percentile(values: list[float], pct: float) -> float:
    """Percentile par interpolation linéaire (méthode « inclusif », comme `numpy`)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct / 100
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[int(rank)]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def load_budget(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PerfError(f"Budget introuvable : {path}") from exc
    except json.JSONDecodeError as exc:
        raise PerfError(f"Budget illisible ({path}) : {exc}") from exc


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def login(api: httpx.AsyncClient, email: str, password: str) -> str:
    response = await api.post("/api/auth/login", json={"email": email, "password": password})
    if response.status_code != 200:
        raise PerfError(f"Connexion refusée ({response.status_code}) : {response.text}")
    return response.json()["access_token"]


async def resolve_scope(
    api: httpx.AsyncClient, token: str, mailbox_address: str
) -> tuple[int, str]:
    accounts = await api.get("/api/mail/accounts", headers=headers(token))
    accounts.raise_for_status()
    mailbox = next(
        (box for box in accounts.json() if box["address"] == mailbox_address), None
    )
    if mailbox is None:
        raise PerfError(f"Adresse absente du compte : {mailbox_address}")
    folders = await api.get(
        "/api/mail/folders",
        params={"mailbox_id": mailbox["id"]},
        headers=headers(token),
    )
    folders.raise_for_status()
    inbox = next(
        (folder["id"] for folder in folders.json() if folder.get("role") == "inbox"), None
    )
    if inbox is None:
        raise PerfError("Aucune Réception (role=inbox) pour cette adresse.")
    return mailbox["id"], inbox


# --- Opérations mesurées ---------------------------------------------------------


def _ok(response: httpx.Response) -> httpx.Response:
    """Valide une réponse ; un 503 (« occupé », `rateLimit`) est rejouable."""
    if response.status_code == 503:
        raise PerfBusy(f"{response.request.url.path} → 503")
    response.raise_for_status()
    return response


async def op_first_page(
    api: httpx.AsyncClient, token: str, mailbox_id: int, folder_id: str
) -> dict[str, Any]:
    response = await api.get(
        "/api/mail/threads",
        params={
            "mailbox_id": mailbox_id,
            "folder_id": folder_id,
            "page": 1,
            "limit": PAGE_LIMIT,
        },
        headers=headers(token),
    )
    return _ok(response).json()


async def op_search(
    api: httpx.AsyncClient, token: str, mailbox_id: int, folder_id: str, query: str
) -> dict[str, Any]:
    response = await api.get(
        "/api/mail/threads",
        params={
            "mailbox_id": mailbox_id,
            "folder_id": folder_id,
            "page": 1,
            "limit": PAGE_LIMIT,
            "q": query,
        },
        headers=headers(token),
    )
    return _ok(response).json()


async def op_open_thread(
    api: httpx.AsyncClient,
    token: str,
    mailbox_id: int,
    thread_id: str,
) -> dict[str, Any]:
    response = await api.get(
        f"/api/mail/threads/{thread_id}",
        params={"mailbox_id": mailbox_id},
        headers=headers(token),
    )
    return _ok(response).json()


async def op_navigation(
    api: httpx.AsyncClient, token: str, mailbox_id: int, folder_id: str
) -> dict[str, Any]:
    response = await api.get(
        "/api/mail/threads",
        params={
            "mailbox_id": mailbox_id,
            "folder_id": folder_id,
            "page": 2,
            "limit": PAGE_LIMIT,
        },
        headers=headers(token),
    )
    return _ok(response).json()


async def _timed(coro) -> tuple[float, Any]:
    started = time.perf_counter()
    result = await coro
    return (time.perf_counter() - started) * 1000.0, result


# Reprise sur serveur occupé (rateLimit) : l'échantillon n'est conservé que si
# l'opération aboutit, sinon on patiente et on rejoue (garde-fou anti-boucle).
BUSY_PAUSE = 0.5
BUSY_LIMIT = 40


async def _retry(factory, *, attempts: int = BUSY_LIMIT) -> Any:
    """Rejoue une opération tant qu'elle répond « occupé » (503 / rateLimit)."""
    for attempt in range(attempts):
        try:
            return await factory()
        except PerfBusy:
            if attempt == attempts - 1:
                raise PerfError("Serveur de messagerie durablement occupé (rateLimit).")
            await asyncio.sleep(BUSY_PAUSE)


async def measure(
    name: str,
    factory,
    *,
    iterations: int,
    counter: Counter,
) -> tuple[Measurement, Any]:
    measurement = Measurement(name=name)
    last: Any = None
    produced = 0
    while produced < iterations:
        counter.reset()
        try:
            elapsed, last = await _timed(factory())
        except PerfBusy:
            measurement.retries += 1
            if measurement.retries > BUSY_LIMIT:
                raise PerfError(
                    f"{name} : serveur de messagerie durablement occupé (rateLimit)."
                )
            await asyncio.sleep(BUSY_PAUSE)
            continue
        measurement.samples.append(elapsed)
        measurement.api_calls = max(measurement.api_calls, counter.calls)
        produced += 1
    return measurement, last


# --- Coût JMAP (best effort, via les journaux de l'API) --------------------------


def jmap_call_count() -> int | None:
    """Compte les lignes de journal JMAP émises par l'API (None si indisponible).

    On lit le journal complet puis on compare deux relevés encadrant **une** requête
    (delta), plutôt qu'une fenêtre temporelle : la granularité à la seconde d'un
    `--since` inclurait les requêtes voisines et gonflerait le compte.
    """
    try:
        completed = subprocess.run(
            ["docker", "compose", "logs", "api", "--no-color"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return sum(
        1 for line in completed.stdout.splitlines() if " outcome=" in line and "jmap " in line
    )


# --- Orchestration ---------------------------------------------------------------


@dataclass
class Report:
    measurements: list[Measurement]
    operations: dict[str, Any]
    items_on_first_page: int
    jmap_per_page: int | None
    iterations: int
    query: str

    def payload(self) -> dict[str, Any]:
        return {
            "iterations": self.iterations,
            "query": self.query,
            "items_on_first_page": self.items_on_first_page,
            "jmap_calls_per_page": self.jmap_per_page,
            "operations": {
                m.name: {
                    "samples": len(m.samples),
                    "api_calls": m.api_calls,
                    "retries": m.retries,
                    "p50_ms": round(m.p50, 2),
                    "p95_ms": round(m.p95, 2),
                    "p99_ms": round(m.p99, 2),
                    "max_ms": round(m.worst, 2),
                }
                for m in self.measurements
            },
        }


async def run(args: argparse.Namespace) -> tuple[Report, list[str]]:
    budget = load_budget(Path(args.budget))
    iterations = args.iterations or int(budget.get("iterations", 20))

    timeout = httpx.Timeout(args.timeout, connect=5.0)
    async with httpx.AsyncClient(base_url=args.api_url, timeout=timeout) as api:
        token = await login(api, args.email, args.password)
        mailbox_id, folder_id = await resolve_scope(api, token, args.mailbox)

        counter = Counter()
        api.event_hooks["request"].append(counter.hook)

        async def first_page() -> dict[str, Any]:
            return await op_first_page(api, token, mailbox_id, folder_id)

        first = await _retry(first_page)
        items = first.get("items") or []
        if not items:
            raise PerfError(
                "Réception vide : chargez le corpus (`./scripts/perf.sh --seed N`) avant de mesurer."
            )
        thread_id = items[0]["thread_id"]

        # Chauffe (connexion, session JMAP, caches) : exclue des statistiques.
        await _retry(first_page)

        jmap_per_page = None
        if not args.no_jmap_count:
            before = jmap_call_count()
            await _retry(first_page)
            await asyncio.sleep(0.3)  # laisse le journal du conteneur se vider
            after = jmap_call_count()
            if before is not None and after is not None:
                jmap_per_page = after - before

        operations = {
            "premier_affichage": lambda: op_first_page(
                api, token, mailbox_id, folder_id
            ),
            "recherche": lambda: op_search(
                api, token, mailbox_id, folder_id, args.query
            ),
            "ouverture_fil": lambda: op_open_thread(
                api, token, mailbox_id, thread_id
            ),
            "navigation": lambda: op_navigation(
                api, token, mailbox_id, folder_id
            ),
        }

        measurements = []
        for name, factory in operations.items():
            measurement, _ = await measure(
                name, factory, iterations=iterations, counter=counter
            )
            measurements.append(measurement)

    report = Report(
        measurements=measurements,
        operations=budget.get("operations", {}),
        items_on_first_page=len(items),
        jmap_per_page=jmap_per_page,
        iterations=iterations,
        query=args.query,
    )
    failures = evaluate(report, budget)
    return report, failures


def evaluate(report: Report, budget: dict[str, Any]) -> list[str]:
    """Compare les mesures au budget. Retourne la liste des dépassements."""
    failures: list[str] = []
    ceilings = budget.get("operations", {})
    for measurement in report.measurements:
        ceiling = ceilings.get(measurement.name)
        if ceiling is None:
            continue
        limit_ms = ceiling.get("p95_ms")
        if limit_ms is not None and measurement.p95 > limit_ms:
            failures.append(
                f"{measurement.name} : p95 {measurement.p95:.0f} ms > budget {limit_ms} ms"
            )
        limit_calls = ceiling.get("api_calls")
        if limit_calls is not None and measurement.api_calls > limit_calls:
            failures.append(
                f"{measurement.name} : {measurement.api_calls} appels API > budget {limit_calls}"
            )
    ceiling_jmap = budget.get("jmap_calls_per_page_max")
    if (
        ceiling_jmap is not None
        and report.jmap_per_page is not None
        and report.jmap_per_page > ceiling_jmap
    ):
        failures.append(
            f"appels JMAP par page : {report.jmap_per_page} > budget {ceiling_jmap}"
        )
    return failures


def render(report: Report) -> str:
    lines = [
        f"Harnais de performance — {report.iterations} itérations, recherche « {report.query} »",
        f"Lignes sur la première page : {report.items_on_first_page} (limite {PAGE_LIMIT})",
        "",
        f"{'opération':<20}{'appels API':>11}{'p50 (ms)':>11}{'p95 (ms)':>11}{'p99 (ms)':>11}",
    ]
    for measurement in report.measurements:
        ceiling = report.operations.get(measurement.name, {}).get("p95_ms")
        mark = ""
        if ceiling is not None:
            mark = " ok" if measurement.p95 <= ceiling else " DÉPASSÉ"
        lines.append(
            f"{measurement.name:<20}{measurement.api_calls:>11}"
            f"{measurement.p50:>11.0f}{measurement.p95:>11.0f}{measurement.p99:>11.0f}  "
            f"{(f'budget {ceiling} ms'):<14}{mark}"
        )
    if report.jmap_per_page is not None:
        lines.append("")
        lines.append(f"Appels JMAP consignés pour une page : {report.jmap_per_page}")
    retries = sum(measurement.retries for measurement in report.measurements)
    if retries:
        lines.append(f"Reprises sur serveur occupé (503/rateLimit) : {retries}")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="perf", description=__doc__)
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--mailbox", default=DEFAULT_MAILBOX)
    parser.add_argument("--query", default=DEFAULT_QUERY, help="Terme de recherche mesuré.")
    parser.add_argument("--iterations", type=int, default=0, help="0 = valeur du budget.")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--budget", default=str(BUDGET_PATH))
    parser.add_argument("--json", dest="json_out", default="", help="Écrit le relevé JSON ici.")
    parser.add_argument(
        "--no-jmap-count",
        action="store_true",
        help="N'interroge pas les journaux Docker pour compter les appels JMAP.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report, failures = asyncio.run(run(args))
    except PerfError as error:
        print(f"❌ {error}", file=sys.stderr)
        return 1
    except httpx.HTTPError as error:
        print(f"❌ Appel HTTP en échec : {error}", file=sys.stderr)
        return 1

    print(render(report))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report.payload(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"\nRelevé écrit : {args.json_out}")

    if failures:
        print("\n❌ Budget dépassé :", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print("\n✅ Budget respecté.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
