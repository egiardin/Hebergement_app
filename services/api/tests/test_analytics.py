"""Tests — Section 2 : Analytics GEO."""
from app.security import create_access_token

KPI_KEYS = {
    "geo_score",
    "ai_visits",
    "crawls",
    "live_fetches",
    "human_referrals",
    "blocked_scrapers",
    "errors_404",
    "avg_latency_ms",
    "bytes_ai",
}


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_client_summary_scoped_to_own_domain(client, client_user):
    resp = client.get("/api/analytics/summary?days=7", headers=_header(client_user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["domain"] == "hotel-a.localhost"
    assert body["days"] == 7
    assert set(body["kpi"]) == KPI_KEYS
    assert body["by_bot"][0]["bot_name"] == "OpenAI"
    assert body["geo_files"]["/robots.txt"] == 4


def test_client_cannot_query_another_domain(client, client_user):
    resp = client.get(
        "/api/analytics/summary?domain=resto-b.localhost",
        headers=_header(client_user),
    )
    assert resp.status_code == 403


def test_admin_summary_requires_domain(client, admin_user):
    resp = client.get("/api/analytics/summary", headers=_header(admin_user))
    assert resp.status_code == 400


def test_admin_summary_with_domain(client, admin_user):
    resp = client.get(
        "/api/analytics/summary?domain=resto-b.localhost&days=30",
        headers=_header(admin_user),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["domain"] == "resto-b.localhost"
    assert body["days"] == 30


def test_export_csv_is_admin_only(client, client_user, admin_user):
    resp = client.get(
        "/api/analytics/export.csv?domain=hotel-a.localhost",
        headers=_header(client_user),
    )
    assert resp.status_code == 403

    resp = client.get(
        "/api/analytics/export.csv?domain=hotel-a.localhost&days=30",
        headers=_header(admin_user),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "day,crawls,live_fetches,referrals,errors_404" in resp.text
    assert "2026-12-07,5,3,1,1" in resp.text
