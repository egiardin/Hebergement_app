import json
import os
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
REPORTS_DIR = ROOT_DIR / "logs" / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def fetch_weekly_json(days: int = 7) -> list[dict]:
    """Agrège les visites de bots IA des N derniers jours directement en JSON depuis PostgreSQL."""
    sql = f"""
    SELECT COALESCE(json_agg(t), '[]'::json) FROM (
        SELECT domain,
               COUNT(*) AS total_hits,
               COUNT(*) FILTER (WHERE bot_category = 'search_bot') AS search_bots,
               COUNT(*) FILTER (WHERE bot_category = 'blocked') AS blocked_scrapers,
               COUNT(*) FILTER (WHERE status = 404) AS errors_404,
               ROUND(AVG(latency_ms)::numeric, 2) AS avg_latency_ms
        FROM bot_hits
        WHERE ts >= NOW() - INTERVAL '{days} days'
        GROUP BY domain
        ORDER BY total_hits DESC
    ) t;
    """
    res = subprocess.run(
        [
            "docker", "compose", "exec", "-T", "postgres",
            "psql", "-U", "admin", "-d", "hebergeur_ia", "-t", "-A", "-c", sql
        ],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout.strip() or "[]")


def ask_llm(stats: list[dict]) -> str:
    """Envoie le JSON agrégé à l'API OpenAI si OPENAI_API_KEY est configurée."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return (
            "*(Mode test sans clé API — ajoutez `OPENAI_API_KEY` dans `.env` pour activer la rédaction IA)*\n\n"
            f"```json\n{json.dumps(stats, indent=2, ensure_ascii=False)}\n```"
        )

    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {
                "role": "system",
                "content": (
                    "Tu es l'analyste d'un hébergeur web IA. Rédige un bilan hebdomadaire clair en français "
                    "pour le client à partir de ces stats JSON : points clés, alertes (ex. 404), et 2 actions concrètes."
                ),
            },
            {"role": "user", "content": json.dumps(stats, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]


def main():
    stats = fetch_weekly_json(days=7)
    report_body = ask_llm(stats)
    date_str = datetime.now().strftime("%Y-%m-%d")
    report_path = REPORTS_DIR / f"rapport-{date_str}.md"

    content = f"# Bilan Hebdomadaire IA — {date_str}\n\n{report_body}\n"
    report_path.write_text(content, encoding="utf-8")
    print(f"✅ Rapport généré : {report_path}\n")
    print(content)


if __name__ == "__main__":
    main()