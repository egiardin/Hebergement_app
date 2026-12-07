import os
import time
import json
import re
from datetime import datetime, timezone
import psycopg2

LOG_PATH = "/var/log/caddy/access.log"
DB_URL = os.environ["DATABASE_URL"]

BOT_RULES = [
    (re.compile(r"OAI-SearchBot|ChatGPT-User", re.I), "OpenAI Search", "search_bot"),
    (re.compile(r"GPTBot", re.I),                     "GPTBot",        "training_bot"),
    (re.compile(r"Claude-SearchBot|Claude-User", re.I), "Claude Search", "search_bot"),
    (re.compile(r"ClaudeBot", re.I),                  "ClaudeBot",     "training_bot"),
    (re.compile(r"PerplexityBot|Perplexity-User", re.I), "Perplexity", "search_bot"),
    (re.compile(r"Bytespider|CCBot", re.I),           "Scraper",       "blocked"),
]

def classify_bot(ua: str):
    for pattern, name, category in BOT_RULES:
        if pattern.search(ua):
            return name, category
    return None, None

def connect_db():
    """Attend que PostgreSQL soit prêt avant de démarrer."""
    while True:
        try:
            conn = psycopg2.connect(DB_URL)
            conn.autocommit = True
            print("✅ Connecté à PostgreSQL")
            return conn
        except Exception as e:
            print(f"⏳ En attente de PostgreSQL... ({e})")
            time.sleep(2)

def tail_file(path: str):
    """Lit le fichier en continu et gère la rotation via l'inode."""
    while not os.path.exists(path):
        print(f"⏳ En attente de {path}...")
        time.sleep(1)

    f = open(path, "r")
    f.seek(0, os.SEEK_END)
    current_inode = os.fstat(f.fileno()).st_ino
    print(f"👀 Écoute active sur {path}")

    while True:
        line = f.readline()
        if line:
            yield line
        else:
            time.sleep(0.5)
            if os.path.exists(path) and os.stat(path).st_ino != current_inode:
                print("🔄 Rotation de log détectée, réouverture...")
                f.close()
                f = open(path, "r")
                current_inode = os.fstat(f.fileno()).st_ino

def main():
    conn = connect_db()
    cur = conn.cursor()

    for line in tail_file(LOG_PATH):
        try:
            data = json.loads(line)
            req = data.get("request", {})
            ua_list = req.get("headers", {}).get("User-Agent", [""])
            ua = ua_list[0] if ua_list else ""

            bot_name, bot_cat = classify_bot(ua)
            if not bot_name:
                continue  # Ignore les visiteurs humains

            domain = req.get("host", "unknown").split(":")[0]
            path = req.get("uri", "/")
            ts = datetime.fromtimestamp(data["ts"], tz=timezone.utc)
            status = data.get("status", 0)
            latency_ms = round(data.get("duration", 0) * 1000, 2)

            cur.execute(
                """INSERT INTO bot_hits (domain, ts, path, bot_name, bot_category, status, latency_ms)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (domain, ts, path, bot_name, bot_cat, status, latency_ms),
            )
            print(f"📥 [{bot_cat}] {bot_name} -> {domain}{path} ({status}) | {latency_ms} ms")
        except Exception as e:
            print(f"⚠️ Erreur parsing ligne : {e}")

if __name__ == "__main__":
    main()