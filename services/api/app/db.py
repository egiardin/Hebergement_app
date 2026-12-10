"""Accès données PostgreSQL (pattern Repository) pour l'API Lot 2.

Le routeur ne parle jamais directement à psycopg2 : il appelle les méthodes de
`PgRepo`. Les tests injectent un faux dépôt via `app.dependency_overrides`.
"""
from datetime import date, datetime, timezone
from typing import Optional

import psycopg2
import psycopg2.extras

from .config import DATABASE_URL


def get_connection():
    """Ouvre une connexion PostgreSQL (utilisée en dépendance FastAPI)."""
    return psycopg2.connect(DATABASE_URL)


def _iso_utc(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_geo_score(crawls: int, live_fetches: int, human_referrals: int, errors_404: int) -> int:
    """Score GEO 0-100 (heuristique documentée).

    - 45 pts max : couverture des crawls (1 pt / crawl)
    - 30 pts max : réponses live (2 pts / live fetch)
    - 25 pts max : clics humains (5 pts / referral)
    - malus : 3 pts par erreur 404
    """
    score = min(crawls, 45) + min(live_fetches * 2, 30) + min(human_referrals * 5, 25)
    score -= errors_404 * 3
    return max(0, min(100, score))


class PgRepo:
    """Dépôt reposant sur une connexion psycopg2."""

    def __init__(self, conn):
        self.conn = conn

    # --- Helpers bas niveau ------------------------------------------------
    def _query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def _one(self, sql: str, params: tuple = ()) -> Optional[dict]:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    # --- Auth --------------------------------------------------------------
    def get_user_by_email(self, email: str) -> Optional[dict]:
        return self._one(
            """
            SELECT u.id, u.email, u.password_hash, u.full_name, u.role, u.org_id,
                   o.name AS org_name, o.domain AS domain, o.plan AS plan
            FROM users u
            LEFT JOIN organizations o ON o.id = u.org_id
            WHERE u.email = %s
            """,
            (email,),
        )

    def get_user_by_id(self, user_id: int) -> Optional[dict]:
        return self._one(
            """
            SELECT u.id, u.email, u.password_hash, u.full_name, u.role, u.org_id,
                   o.name AS org_name, o.domain AS domain, o.plan AS plan
            FROM users u
            LEFT JOIN organizations o ON o.id = u.org_id
            WHERE u.id = %s
            """,
            (user_id,),
        )

    # --- Utilisateurs & droits d'accès (Lot 8) ----------------------------
    def list_org_users(self, org_id: int) -> list[dict]:
        """Logins d'une organisation et les boîtes qui leur sont rattachées."""
        return self._query(
            """
            SELECT u.id, u.email, u.full_name, u.role,
                   COALESCE(array_agg(um.mailbox_id ORDER BY um.mailbox_id)
                            FILTER (WHERE um.mailbox_id IS NOT NULL),
                            ARRAY[]::int[]) AS mailbox_ids
              FROM users u
              LEFT JOIN user_mailboxes um ON um.user_id = u.id
             WHERE u.org_id = %s
             GROUP BY u.id
             ORDER BY u.id
            """,
            (org_id,),
        )

    def list_org_mailboxes(self, org_id: int) -> list[dict]:
        return self._query(
            """
            SELECT id, address, display_name
              FROM mailboxes
             WHERE org_id = %s
             ORDER BY is_default DESC, id
            """,
            (org_id,),
        )

    def create_user(
        self, org_id: int, email: str, password_hash: str, full_name: str, role: str
    ) -> Optional[dict]:
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                INSERT INTO users (org_id, email, password_hash, full_name, role)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, email, full_name, role
                """,
                (org_id, email, password_hash, full_name, role),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def set_user_mailboxes(self, user_id: int, mailbox_ids: list[int]) -> None:
        """Remplace les rattachements d'un login (liste vide = propriétaire)."""
        with self.conn, self.conn.cursor() as cur:
            cur.execute("DELETE FROM user_mailboxes WHERE user_id = %s", (user_id,))
            if mailbox_ids:
                cur.executemany(
                    "INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (%s, %s)",
                    [(user_id, mailbox_id) for mailbox_id in mailbox_ids],
                )

    # --- Organisations / Admin --------------------------------------------
    def get_org(self, org_id: int) -> Optional[dict]:
        return self._one(
            "SELECT id, name, domain, plan FROM organizations WHERE id = %s",
            (org_id,),
        )

    def list_orgs_with_stats(self, days: int = 7) -> list[dict]:
        return self._query(
            """
            SELECT o.id, o.name, o.domain, o.plan,
                   (SELECT COUNT(*) FROM mailboxes m WHERE m.org_id = o.id) AS mailbox_count,
                   (SELECT COUNT(*) FROM bot_hits b
                     WHERE b.domain = o.domain
                       AND b.ts >= NOW() - make_interval(days => %s)) AS hits_7d
            FROM organizations o
            ORDER BY o.id
            """,
            (days,),
        )

    # --- Analytics GEO -----------------------------------------------------
    def analytics_summary(self, domain: str, days: int) -> dict:
        kpi_row = self._one(
            """
            SELECT
              COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
              COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
              COUNT(*) FILTER (WHERE hit_type = 'referral') AS human_referrals,
              COUNT(*) FILTER (WHERE bot_category = 'blocked') AS blocked_scrapers,
              COUNT(*) FILTER (WHERE status = 404)          AS errors_404,
              COALESCE(AVG(latency_ms), 0)                  AS avg_latency_ms,
              COALESCE(SUM(bytes_sent), 0)                  AS bytes_ai
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
            """,
            (domain, days),
        ) or {}

        crawls = int(kpi_row.get("crawls") or 0)
        live = int(kpi_row.get("live_fetches") or 0)
        refs = int(kpi_row.get("human_referrals") or 0)
        errors = int(kpi_row.get("errors_404") or 0)

        kpi = {
            "geo_score": compute_geo_score(crawls, live, refs, errors),
            "ai_visits": crawls + live + refs,
            "crawls": crawls,
            "live_fetches": live,
            "human_referrals": refs,
            "blocked_scrapers": int(kpi_row.get("blocked_scrapers") or 0),
            "errors_404": errors,
            "avg_latency_ms": round(float(kpi_row.get("avg_latency_ms") or 0), 2),
            "bytes_ai": int(kpi_row.get("bytes_ai") or 0),
        }

        by_bot = [
            {"bot_name": r["bot_name"], "hits": int(r["hits"])}
            for r in self._query(
                """
                SELECT bot_name, COUNT(*) AS hits
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY bot_name ORDER BY hits DESC
                """,
                (domain, days),
            )
        ]

        timeline = [
            {
                "day": r["day"],
                "crawls": int(r["crawls"]),
                "live_fetches": int(r["live_fetches"]),
                "referrals": int(r["referrals"]),
            }
            for r in self._query(
                """
                SELECT to_char(date_trunc('day', ts), 'YYYY-MM-DD') AS day,
                       COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
                       COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
                       COUNT(*) FILTER (WHERE hit_type = 'referral') AS referrals
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY 1 ORDER BY 1
                """,
                (domain, days),
            )
        ]

        top_pages = [
            {
                "domain": r["domain"],
                "path": r["path"],
                "hits": int(r["hits"]),
                "live_hits": int(r["live_hits"]),
                "human_clicks": int(r["human_clicks"]),
            }
            for r in self._query(
                """
                SELECT domain, path, COUNT(*) AS hits,
                       COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_hits,
                       COUNT(*) FILTER (WHERE hit_type = 'referral') AS human_clicks
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY domain, path ORDER BY hits DESC LIMIT 10
                """,
                (domain, days),
            )
        ]

        alerts_404 = [
            {
                "domain": r["domain"],
                "path": r["path"],
                "bot_name": r["bot_name"],
                "hits": int(r["hits"]),
            }
            for r in self._query(
                """
                SELECT domain, path, bot_name, COUNT(*) AS hits
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                  AND status = 404
                GROUP BY domain, path, bot_name ORDER BY hits DESC LIMIT 20
                """,
                (domain, days),
            )
        ]

        geo_files = {"/llms.txt": 0, "/robots.txt": 0, "/sitemap.xml": 0}
        for r in self._query(
            """
            SELECT path, COUNT(*) AS hits
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
              AND path IN ('/llms.txt', '/robots.txt', '/sitemap.xml')
            GROUP BY path
            """,
            (domain, days),
        ):
            geo_files[r["path"]] = int(r["hits"])

        return {
            "domain": domain,
            "days": days,
            "kpi": kpi,
            "by_bot": by_bot,
            "timeline": timeline,
            "top_pages": top_pages,
            "alerts_404": alerts_404,
            "geo_files": geo_files,
        }

    def analytics_daily_rows(self, domain: str, days: int) -> list[dict]:
        return self._query(
            """
            SELECT to_char(date_trunc('day', ts), 'YYYY-MM-DD') AS day,
                   COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
                   COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
                   COUNT(*) FILTER (WHERE hit_type = 'referral') AS referrals,
                   COUNT(*) FILTER (WHERE status = 404)          AS errors_404
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
            GROUP BY 1 ORDER BY 1
            """,
            (domain, days),
        )

    # --- Dashboard hôtelier V1 --------------------------------------------
    def get_org_by_domain(self, domain: str) -> Optional[dict]:
        return self._one(
            "SELECT id, name, domain, plan FROM organizations WHERE domain = %s",
            (domain,),
        )

    def get_site_by_key(self, site_key: str) -> Optional[dict]:
        """Résout la clé publique de collecte d'un site vers son organisation."""
        return self._one(
            "SELECT id, org_id, domain FROM sites WHERE site_key = %s",
            (site_key,),
        )

    def insert_site_events(self, rows: list[tuple]) -> int:
        """Insère un lot d'événements ; les réémissions (même `event_key`) sont ignorées."""
        if not rows:
            return 0
        with self.conn, self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO site_events
                    (domain, session_id, event_type, action, path, referer,
                     utm_source, utm_medium, utm_campaign, event_key, occurred_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (domain, event_key) DO NOTHING
                """,
                rows,
            )
            return cur.rowcount or 0

    def site_events_first_ts(self, domain: str) -> Optional[datetime]:
        """Instant du premier événement jamais reçu pour ce domaine (couverture)."""
        row = self._one(
            "SELECT MIN(occurred_at) AS first_at FROM site_events WHERE domain = %s",
            (domain,),
        )
        return row["first_at"] if row else None

    def count_site_events_since(self, domain: str, since: datetime) -> int:
        """Événements reçus depuis `since` (borne de débit, horodatage serveur)."""
        row = self._one(
            """
            SELECT COUNT(*) AS n FROM site_events
            WHERE domain = %s AND received_at >= %s
            """,
            (domain, since),
        )
        return int((row or {}).get("n") or 0)

    def list_site_events(self, domain: str, start, end) -> list[dict]:
        """Événements d'une fenêtre [start, end[ — lus par le moteur de métriques."""
        return self._query(
            """
            SELECT id, session_id, event_type, action, path, referer,
                   utm_source, utm_medium, utm_campaign, occurred_at AS ts
            FROM site_events
            WHERE domain = %s AND occurred_at >= %s AND occurred_at < %s
            ORDER BY occurred_at, id
            """,
            (domain, start, end),
        )

    def list_bot_content_rows(self, domain: str, start, end) -> list[dict]:
        """Contenus demandés par les services IA sur la fenêtre (carte D)."""
        return self._query(
            """
            SELECT bot_name, bot_category, path,
                   COUNT(*) AS requests,
                   COUNT(*) FILTER (WHERE status < 400) AS ok
            FROM bot_hits
            WHERE domain = %s AND ts >= %s AND ts < %s
            GROUP BY bot_name, bot_category, path
            ORDER BY requests DESC
            """,
            (domain, start, end),
        )

    # --- Documents ---------------------------------------------------------
    def list_documents(self, org_id: Optional[int], doc_type: Optional[str]) -> list[dict]:
        rows = self._query(
            """
            SELECT id, doc_type, title, period_start, period_end,
                   amount_cents, status, created_at
            FROM documents
            WHERE (%s::int IS NULL OR org_id = %s)
              AND (%s::text IS NULL OR doc_type = %s)
            ORDER BY created_at DESC
            """,
            (org_id, org_id, doc_type, doc_type),
        )
        return [self._serialize_document(r) for r in rows]

    def get_document(self, doc_id: int) -> Optional[dict]:
        return self._one(
            """
            SELECT id, org_id, doc_type, title, period_start, period_end,
                   file_path, amount_cents, status, created_at
            FROM documents WHERE id = %s
            """,
            (doc_id,),
        )

    @staticmethod
    def _serialize_document(row: dict) -> dict:
        period_start: Optional[date] = row.get("period_start")
        period_end: Optional[date] = row.get("period_end")
        return {
            "id": row["id"],
            "doc_type": row["doc_type"],
            "title": row["title"],
            "period_start": period_start.isoformat() if period_start else None,
            "period_end": period_end.isoformat() if period_end else None,
            "amount_cents": row.get("amount_cents"),
            "status": row["status"],
            "created_at": _iso_utc(row.get("created_at")),
        }
