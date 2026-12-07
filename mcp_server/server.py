import re
import subprocess
from pathlib import Path
from mcp.server.mcpserver import MCPServer

# Racine du projet (parent du dossier mcp_server/)
ROOT_DIR = Path(__file__).resolve().parent.parent
CADDYFILE = ROOT_DIR / "caddy" / "Caddyfile"
SITES_DIR = ROOT_DIR / "caddy" / "sites"

mcp = MCPServer("hebergeur-ia-admin")


def run_cmd(args: list[str]) -> tuple[bool, str]:
    """Exécute une commande dans la racine du projet."""
    res = subprocess.run(args, cwd=ROOT_DIR, capture_output=True, text=True)
    output = (res.stdout + "\n" + res.stderr).strip()
    return res.returncode == 0, output


@mcp.tool()
def check_health() -> str:
    """Vérifie l'état des conteneurs Docker (Caddy, PostgreSQL, Collector)."""
    ok, out = run_cmd(["docker", "compose", "ps"])
    return out if ok else f"Erreur Docker : {out}"


@mcp.tool()
def get_bot_stats(domain: str = "", days: int = 7) -> str:
    """Retourne le nombre de visites de bots IA sur les N derniers jours."""
    days = max(1, min(int(days), 90))
    where_domain = ""
    if domain:
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", domain):
            return "Nom de domaine invalide."
        where_domain = f"AND domain = '{domain}'"

    sql = f"""
    SELECT domain, bot_name, bot_category, status, COUNT(*) AS hits,
           ROUND(AVG(latency_ms)::numeric, 2) AS avg_ms
    FROM bot_hits
    WHERE ts >= NOW() - INTERVAL '{days} days' {where_domain}
    GROUP BY domain, bot_name, bot_category, status
    ORDER BY hits DESC;
    """
    ok, out = run_cmd([
        "docker", "compose", "exec", "-T", "postgres",
        "psql", "-U", "admin", "-d", "hebergeur_ia", "-c", sql
    ])
    return out if ok else f"Erreur SQL : {out}"


@mcp.tool()
def add_client_site(domain: str, title: str = "Nouveau site client") -> str:
    """Ajoute un nouveau site client, met à jour le Caddyfile et recharge Caddy à chaud."""
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", domain):
        return "Erreur : nom de domaine invalide (lettres, chiffres, tirets et points uniquement)."

    site_folder = SITES_DIR / domain
    if site_folder.exists():
        return f"Le site {domain} existe déjà."

    # 1. Créer le dossier et la page d'accueil
    site_folder.mkdir(parents=True, exist_ok=True)
    (site_folder / "index.html").write_text(
        f"<!DOCTYPE html><html lang='fr'><head><meta charset='UTF-8'><title>{title}</title></head>"
        f"<body><h1>{title}</h1><p>Hébergé sur mon serveur IA.</p></body></html>\n",
        encoding="utf-8",
    )

    # 2. Ajouter le bloc dans le Caddyfile (http:// automatique si .localhost)
    caddy_host = f"http://{domain}" if domain.endswith(".localhost") else domain
    block = f"""
{caddy_host} {{
    @bad_bots {{
        header User-Agent *Bytespider*
        header User-Agent *CCBot*
    }}
    respond @bad_bots "Access denied" 403

    log {{
        output file /var/log/caddy/access.log {{
            roll_size 50mb
            roll_keep 5
        }}
        format json
    }}

    root * /srv/sites/{domain}
    encode zstd gzip
    file_server
}}
"""
    with CADDYFILE.open("a", encoding="utf-8") as f:
        f.write(block)

    # 3. Recharger Caddy à chaud sans couper les autres sites
    ok, out = run_cmd([
        "docker", "compose", "exec", "-T", "caddy",
        "caddy", "reload", "--config", "/etc/caddy/Caddyfile"
    ])
    if not ok:
        return f"Site créé mais erreur au reload Caddy : {out}"

    return f"✅ Site {domain} déployé et Caddy rechargé à chaud sans coupure."


if __name__ == "__main__":
    mcp.run()