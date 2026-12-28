#!/usr/bin/env python3
"""Recette — conservation d'une boîte à travers les migrations du lot.

Le scénario rejoue la **montée en charge** du lot, sur des services **réels**
(PostgreSQL 16 et Stalwart 1.2.4 d'une pile isolée) :

1. une boîte est créée avec la **version antérieure** du code (commit précédant
   la migration 007) sur un schéma 001→006 : un **message témoin** y est livré
   par SMTP entrant (identifié par un `Message-ID` unique), un **brouillon** y est
   enregistré par l'API, et la boîte est **attribuée** à un utilisateur ;
2. l'**état réel** de la boîte est figé (identifiants stables, compte Stalwart,
   **dossier observé** du témoin, mot-clé `$draft` du brouillon) — aucune
   assertion n'est fondée sur un total figé ni sur un dossier supposé ;
3. les **migrations du lot** (007 puis 008) sont appliquées dans l'ordre
   documenté, puis le **rapprochement** (`fixtures reconcile`) est joué en
   `--dry-run`, en réel, puis **rejoué** ;
4. chacun des contrôles décrits par la recette est vérifié sur l'état observé.

L'assertion reste **active** : toute régression produit un écart attendu/observé
et un code de sortie non nul.

La pile (PostgreSQL + Stalwart) est **supposée lancée** : le script ne fait que
créer une **base dédiée**, deux conteneurs d'API éphémères (code antérieur / code
courant) sur son réseau, puis nettoie. Tous les points d'entrée sont paramétrables
par variables d'environnement ; les valeurs par défaut visent la pile de recette
locale (voir `docs/PREPROD.md`). Aucun mot de passe n'est affiché.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import psycopg2
from cryptography.fernet import Fernet

REPO = Path(__file__).resolve().parents[2]
PREV_SHA_DEFAULT = "a90331ff76053d2e19c4f65d8f454715731279c1"


def env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value else default


CFG = {
    "prev_sha": env("RECETTE_PREV_SHA", PREV_SHA_DEFAULT),
    "pg_container": env("RECETTE_PG_CONTAINER", "recette-postgres-1"),
    "pg_user": env("RECETTE_PG_USER", "recette"),
    "pg_password": env("RECETTE_PG_PASSWORD", "recettepw"),
    "pg_host": env("RECETTE_PG_HOST", "localhost"),
    "pg_port": env("RECETTE_PG_PORT", "15432"),
    "db": env("RECETTE_DB", "recette_conservation"),
    "network": env("RECETTE_NETWORK", "recette_default"),
    "image": env("RECETTE_API_IMAGE", "mon-hebergeur-ia-api:latest"),
    "prelot_name": env("RECETTE_PRELOT_CONTAINER", "recette-conservation-prelot"),
    "prelot_port": env("RECETTE_PRELOT_PORT", "18002"),
    "current_name": env("RECETTE_CURRENT_CONTAINER", "recette-conservation-current"),
    "current_port": env("RECETTE_CURRENT_PORT", "18003"),
    "jmap_url": env("RECETTE_STALWART_JMAP_URL", "http://stalwart:8080/jmap/session"),
    "recovery_admin": env("RECETTE_RECOVERY_ADMIN", "recovery:RecetteDev123!"),
    "mail_key": env("RECETTE_MAIL_KEY", "QtOWZYiJ9qMTy40bgLfS5YdNLq7gI05ZkFoewIjjsIQ="),
    "jwt_secret": env("RECETTE_JWT_SECRET", "recette-jwt-secret-please-change-32bytes"),
    "domain": env("RECETTE_HOTEL_DOMAIN", "hotel-a.localhost"),
    "admin_email": env("RECETTE_ADMIN_EMAIL", "admin@pierre-ai.fr"),
    "admin_password": env("RECETTE_ADMIN_PASSWORD", "admin1234"),
    "user_email": env("RECETTE_USER_EMAIL", "direction@hotel-a.localhost"),
    "user_password": env("RECETTE_USER_PASSWORD", "hotel1234"),
    "mailbox_password": env("RECETTE_MAILBOX_PASSWORD", "HotelTest123!"),
}

WORKDIR = Path(tempfile.gettempdir()) / "recette-conservation"
PROBE_PATH = WORKDIR / "probe.py"

# Sonde SMTP/JMAP exécutée **dans** un conteneur de l'isolat (réseau Compose) :
# elle joint `stalwart:25` (SMTP entrant) et `stalwart:8080` (JMAP) sans exposer
# de port. Une seule ligne JSON sur stdout, aucun secret imprimé.
PROBE_SOURCE = '''"""Sonde SMTP / JMAP de la recette de conservation (bibliothèque standard)."""
import base64
import json
import smtplib
import sys
import urllib.error
import urllib.request
from email.message import EmailMessage

HOST = "stalwart"
USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail"]
PROPS = ["subject", "keywords", "mailboxIds", "preview", "header:Message-ID:asMessageIds"]


def _basic(user, pw):
    raw = base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()
    return {"Authorization": "Basic " + raw}


def _get(user, pw, path):
    req = urllib.request.Request("http://%s:8080%s" % (HOST, path), headers=_basic(user, pw))
    with urllib.request.urlopen(req) as response:
        return json.loads(response.read())


def _post(user, pw, payload):
    headers = dict(_basic(user, pw), **{"Content-Type": "application/json"})
    req = urllib.request.Request(
        "http://%s:8080/jmap/" % HOST,
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req) as response:
        return json.loads(response.read())


def _account(user, pw):
    return _get(user, pw, "/jmap/session")["primaryAccounts"]["urn:ietf:params:jmap:mail"]


def _roles(user, pw, account):
    call = {"using": USING, "methodCalls": [["Mailbox/get", {"accountId": account}, "0"]]}
    boxes = _post(user, pw, call)["methodResponses"][0][1]["list"]
    return {b["id"]: (b.get("role") or b.get("name")) for b in boxes}


def _emails(user, pw, account, ids=None):
    if ids is None:
        query = {"using": USING, "methodCalls": [["Email/query", {"accountId": account, "limit": 500}, "0"]]}
        ids = _post(user, pw, query)["methodResponses"][0][1]["ids"]
    if not ids:
        return []
    call = {"using": USING, "methodCalls": [["Email/get", {"accountId": account, "ids": ids, "properties": PROPS}, "1"]]}
    return _post(user, pw, call)["methodResponses"][0][1]["list"]


def _shape(roles, mail):
    folder = sorted(roles.get(key, key) for key in mail["mailboxIds"])
    traces = [x.strip("<>") for x in (mail.get("header:Message-ID:asMessageIds") or [])]
    return {
        "email_id": mail["id"],
        "subject": mail.get("subject"),
        "folder_role": ",".join(folder),
        "keywords": sorted(mail.get("keywords") or {}),
        "preview": (mail.get("preview") or "")[:120],
        "message_ids": traces,
    }


def smtp_in(to, subject, body, message_id):
    message = EmailMessage()
    message["From"] = "postmaster@" + to.split("@")[-1]
    message["To"] = to
    message["Subject"] = subject
    message["Message-ID"] = message_id
    message.set_content(body)
    try:
        client = smtplib.SMTP(HOST, 25, timeout=25)
        client.ehlo()
        client.mail(message["From"])
        code_r, resp_r = client.rcpt(to)
        if code_r not in (250, 251):
            client.quit()
            return {"ok": False, "code": code_r, "detail": "RCPT refuse: %s" % resp_r}
        code_d, resp_d = client.data(message.as_bytes())
        client.quit()
        return {"ok": code_d == 250, "code": code_d, "detail": "RCPT:%s DATA:%s" % (code_r, code_d)}
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


def jmap_session(user, pw):
    try:
        return {"ok": True, "account_id": _account(user, pw)}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "code": exc.code, "detail": "JMAP refuse: %s" % exc.code}
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


def jmap_witness(user, pw, message_id):
    wanted = message_id.strip("<>")
    try:
        account = _account(user, pw)
        roles = _roles(user, pw, account)
        for mail in _emails(user, pw, account):
            if wanted in [x.strip("<>") for x in (mail.get("header:Message-ID:asMessageIds") or [])]:
                return dict({"ok": True, "found": True}, **_shape(roles, mail))
        return {"ok": True, "found": False}
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


def jmap_email(user, pw, email_id):
    try:
        account = _account(user, pw)
        roles = _roles(user, pw, account)
        mails = _emails(user, pw, account, ids=[email_id])
        if not mails:
            return {"ok": True, "found": False}
        return dict({"ok": True, "found": True}, **_shape(roles, mails[0]))
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


def jmap_count(user, pw):
    try:
        account = _account(user, pw)
        return {"ok": True, "total": len(_emails(user, pw, account))}
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


COMMANDS = {
    "smtp-in": lambda a: smtp_in(*a),
    "jmap-session": lambda a: jmap_session(*a),
    "jmap-witness": lambda a: jmap_witness(*a),
    "jmap-email": lambda a: jmap_email(*a),
    "jmap-count": lambda a: jmap_count(*a),
}


if __name__ == "__main__":
    print(json.dumps(COMMANDS[sys.argv[1]](sys.argv[2:]), ensure_ascii=False))
'''


# --- Plomberie ----------------------------------------------------------------------

RESULTS: list[tuple[bool, str, str]] = []


def sh(args: list[str], *, check: bool = True, stdin: str | None = None, timeout: int = 300):
    proc = subprocess.run(args, capture_output=True, text=True, input=stdin, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}\n-- code {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


def check(ok: bool, label: str, extra: str = "") -> bool:
    RESULTS.append((ok, label, extra))
    print(f"  {'✓' if ok else '✗'} {label}" + (f" — {extra}" if extra else ""))
    return ok


def step(text: str) -> None:
    print(f"\n== {text} ==")


def dsn() -> str:
    return (
        f"postgresql://{CFG['pg_user']}:{CFG['pg_password']}"
        f"@{CFG['pg_host']}:{CFG['pg_port']}/{CFG['db']}"
    )


def db_query(sql: str, args: tuple = ()):
    with psycopg2.connect(dsn()) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()


def db_one(sql: str, args: tuple = ()):
    rows = db_query(sql, args)
    return rows[0] if rows else None


def psql(sql_text: str) -> None:
    sh(
        ["docker", "exec", "-i", CFG["pg_container"], "psql",
         "-U", CFG["pg_user"], "-d", CFG["db"], "-v", "ON_ERROR_STOP=1", "-q", "-f", "-"],
        stdin=sql_text,
    )


def probe(container: str, *args: str) -> dict:
    proc = sh(["docker", "exec", container, "python", "/recette/probe.py", *args], check=False)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "detail": (proc.stdout + proc.stderr)[-400:]}


def api(port: str, path: str, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.get(f"http://localhost:{port}/api{path}", headers=headers, timeout=60)


def login(port: str, email: str, password: str) -> str:
    response = httpx.post(
        f"http://localhost:{port}/api/auth/login",
        json={"email": email, "password": password},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def wait_api(port: str, name: str) -> None:
    for _ in range(90):
        try:
            if httpx.get(f"http://localhost:{port}/api/health", timeout=5).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError(f"l'API {name} (port {port}) n'est pas devenue disponible")


def run_api_container(name: str, port: str, app_dir: Path | None, fixtures_dir: Path | None) -> None:
    sh(["docker", "rm", "-f", name], check=False)
    mounts = ["-v", f"{WORKDIR}:/recette:ro"]
    mounts += ["-v", f"{WORKDIR / 'documents'}:/data/documents"]
    if app_dir is not None:
        mounts += ["-v", f"{app_dir}:/app/app:ro"]
    if fixtures_dir is not None:
        mounts += ["-v", f"{fixtures_dir}:/app/fixtures:ro"]
    sh([
        "docker", "run", "-d", "--name", name, "--network", CFG["network"],
        "-p", f"{port}:8000", *mounts,
        "-e", f"DATABASE_URL=postgresql://{CFG['pg_user']}:{CFG['pg_password']}@postgres:5432/{CFG['db']}",
        "-e", f"JWT_SECRET={CFG['jwt_secret']}",
        "-e", f"MAIL_CREDENTIALS_KEY={CFG['mail_key']}",
        "-e", f"STALWART_JMAP_URL={CFG['jmap_url']}",
        "-e", f"JMAP_SESSION_URL={CFG['jmap_url']}",
        "-e", f"STALWART_ADMIN_URL={CFG['jmap_url']}",
        "-e", f"STALWART_SESSION_URL={CFG['jmap_url']}",
        "-e", f"STALWART_RECOVERY_ADMIN={CFG['recovery_admin']}",
        "-e", f"PILOT_MAILBOX_PASSWORD={CFG['mailbox_password']}",
        "-e", "DOCUMENTS_DIR=/data/documents",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        CFG["image"],
    ])
    wait_api(port, name)


# --- Étapes de la recette -----------------------------------------------------------

def check_stack() -> None:
    step("Vérification de la pile isolée")
    sh(["docker", "network", "inspect", CFG["network"]])
    for container in (CFG["pg_container"],):
        state = sh(["docker", "inspect", "-f", "{{.State.Health.Status}}", container]).stdout.strip()
        if state != "healthy":
            raise RuntimeError(f"{container} n'est pas sain ({state})")
    print(f"  réseau {CFG['network']} et {CFG['pg_container']} disponibles")


def extract_previous_version() -> tuple[Path, Path]:
    step("Extraction du code antérieur au lot")
    root = WORKDIR / "prelot"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    archive = WORKDIR / "prelot.tar"
    sh(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(archive), CFG["prev_sha"],
        "services/api/app", "services/api/fixtures"])
    sh(["tar", "-x", "-f", str(archive), "-C", str(root)])
    app_dir = root / "services" / "api" / "app"
    fixtures_dir = root / "services" / "api" / "fixtures"
    if not (app_dir / "main.py").exists():
        raise RuntimeError("code antérieur introuvable après extraction")
    print(f"  commit {CFG['prev_sha'][:12]} extrait dans {root}")
    return app_dir, fixtures_dir


def reset_database() -> None:
    step("Base dédiée — schéma 001→006")
    sh(["docker", "exec", CFG["pg_container"], "psql", "-U", CFG["pg_user"], "-d", "postgres",
        "-v", "ON_ERROR_STOP=1", "-q",
        "-c", f'DROP DATABASE IF EXISTS "{CFG["db"]}" WITH (FORCE)',
        "-c", f'CREATE DATABASE "{CFG["db"]}" OWNER "{CFG["pg_user"]}"'])
    psql((REPO / "db" / "init.sql").read_text())
    migrations = sorted((REPO / "services" / "api" / "migrations").glob("0*.sql"))
    applied = []
    for migration in migrations:
        if int(migration.name[:3]) > 6:
            continue
        psql(migration.read_text())
        applied.append(migration.name)
    print(f"  {len(applied)} migrations appliquées : {', '.join(applied)}")


def apply_lot_migrations() -> list[str]:
    step("Migrations du lot (ordre documenté)")
    applied = []
    for name in ("007_mailbox_operations.sql", "008_mailbox_permission_reference.sql"):
        psql((REPO / "services" / "api" / "migrations" / name).read_text())
        applied.append(name)
        print(f"  {name} appliquée")
    return applied


def seal_previous_state(prelot_container: str) -> dict:
    step("État réel de la boîte avant migrations")
    sh(["docker", "exec", prelot_container, "python", "-m", "fixtures", "prepare"])
    org_id = db_one("SELECT id FROM organizations WHERE domain = %s", (CFG["domain"],))[0]
    user_id = db_one("SELECT id FROM users WHERE email = %s", (CFG["user_email"],))[0]
    admin_token = login(CFG["prelot_port"], CFG["admin_email"], CFG["admin_password"])

    local_part = "conservation" + uuid.uuid4().hex[:8]
    address = f"{local_part}@{CFG['domain']}"
    print(f"  boîte dédiée : {address}")

    sh(["docker", "exec", prelot_container, "python", "-m", "fixtures", "mailboxes",
        "--domain", CFG["domain"], "--mailboxes", f"{local_part}:Conservation"])

    columns = {row[0] for row in db_query(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'mailboxes'")}
    assert "stalwart_account_id" not in columns, (
        "attendu : schéma d'avant la migration 007 (aucune preuve Stalwart en base)")
    box_id, state = db_one("SELECT id, state FROM mailboxes WHERE address = %s", (address,))
    account_id = None  # la colonne `stalwart_account_id` (migration 007) n'existe pas encore

    # Rattachement de la direction à la boîte (via la console), en préservant
    # les boîtes déjà attribuées à cet utilisateur.
    existing = [row[0] for row in db_query(
        "SELECT mailbox_id FROM user_mailboxes WHERE user_id = %s", (user_id,))]
    granted = sorted(set(existing) | {box_id})
    role = httpx.put(
        f"http://localhost:{CFG['prelot_port']}/api/admin/users/{user_id}/org-role",
        headers={"Authorization": f"Bearer {admin_token}"}, json={"org_role": "admin"}, timeout=30)
    role.raise_for_status()
    assign = httpx.put(
        f"http://localhost:{CFG['prelot_port']}/api/admin/users/{user_id}/mailboxes",
        headers={"Authorization": f"Bearer {admin_token}"}, json={"mailbox_ids": granted}, timeout=30)
    assign.raise_for_status()

    secret = Fernet(CFG["mail_key"].encode()).decrypt(
        db_one("SELECT credentials_encrypted FROM mailboxes WHERE id = %s", (box_id,))[0].encode()
    ).decode()
    token = login(CFG["prelot_port"], CFG["user_email"], CFG["user_password"])

    # Message témoin : identifié par un Message-ID unique, attendu jusqu'à sa remise.
    message_id = f"<conservation-{uuid.uuid4().hex}@pierre.localhost>"
    subject = f"Conservation {uuid.uuid4().hex[:8]}"
    sent = probe(prelot_container, "smtp-in", address, subject, "Message témoin d'avant le lot", message_id)
    assert sent.get("ok"), f"livraison SMTP refusée : {sent}"
    witness = {}
    for _ in range(40):
        witness = probe(prelot_container, "jmap-witness", address, secret, message_id)
        if witness.get("found"):
            break
        time.sleep(1)
    assert witness.get("found"), f"le message témoin n'est pas remis : {witness}"

    # Brouillon enregistré par l'API Pierre (la boîte doit être attribuée avant).
    draft_subject = f"Brouillon {uuid.uuid4().hex[:8]}"
    draft = httpx.post(
        f"http://localhost:{CFG['prelot_port']}/api/mail/drafts",
        headers={"Authorization": f"Bearer {token}"},
        json={"mailbox_id": box_id, "to": [f"contact@{CFG['domain']}"],
              "subject": draft_subject, "html_body": "<p>Brouillon d'avant le lot</p>"},
        timeout=60,
    )
    draft.raise_for_status()
    draft_id = draft.json()["draft_id"]
    draft_state = probe(prelot_container, "jmap-email", address, secret, draft_id)

    account = probe(prelot_container, "jmap-session", address, secret)
    state_json = {
        "org_id": org_id,
        "box_id": box_id,
        "address": address,
        "user_id": user_id,
        "mailbox_state_before": state,
        "stalwart_account_id": account.get("account_id"),
        "account_proved_before": account_id,
        "message_id": message_id,
        "message_subject": witness.get("subject"),
        "message_folder": witness.get("folder_role"),
        "message_preview": witness.get("preview"),
        "draft_id": draft_id,
        "draft_subject": draft_subject,
        "draft_keywords": draft_state.get("keywords"),
        "assigned": len(granted),
    }
    (WORKDIR / "prelot_state.json").write_text(json.dumps(state_json, ensure_ascii=False, indent=2))
    print(f"  compte Stalwart prouvé : {account.get('account_id')}")
    print(f"  témoin observé dans : {witness.get('folder_role')}")
    print(f"  brouillon {draft_id} mots-clés : {draft_state.get('keywords')}")
    assert "$draft" in (draft_state.get("keywords") or []), "le brouillon ne porte pas $draft avant le lot"
    return state_json


def table_snapshot() -> dict:
    mailboxes = db_query(
        "SELECT id, address, state, stalwart_account_id, credentials_encrypted"
        " FROM mailboxes ORDER BY id")
    links = db_query("SELECT user_id, mailbox_id FROM user_mailboxes ORDER BY user_id, mailbox_id")
    return {
        "mailboxes": [list(map(str, row)) for row in mailboxes],
        "links": [list(map(str, row)) for row in links],
    }


def reconcile(container: str, org_id: int, *, dry_run: bool) -> tuple[str, dict]:
    args = ["docker", "exec", container, "python", "-m", "fixtures", "reconcile",
            "--org-id", str(org_id)]
    if dry_run:
        args.append("--dry-run")
    proc = sh(args)
    return proc.stdout.strip(), table_snapshot()


def report(state: dict, current_container: str) -> int:
    step("Contrôles de conservation")
    address = state["address"]
    box_id = state["box_id"]
    secret = Fernet(CFG["mail_key"].encode()).decrypt(
        db_one("SELECT credentials_encrypted FROM mailboxes WHERE id = %s", (box_id,))[0].encode()
    ).decode()

    # 1) même boîte, même compte Stalwart, même secret qui se connecte
    row = db_one("SELECT id, address, state, stalwart_account_id FROM mailboxes WHERE id = %s", (box_id,))
    check(row is not None and row[1] == address and row[2] == "active",
          "même boîte (id et adresse), active après rapprochement",
          f"id={row[0] if row else None} état={row[2] if row else None}")
    check(row is not None and row[3] == state["stalwart_account_id"],
          "boîte rattachée au même compte Stalwart",
          f"attendu={state['stalwart_account_id']} observé={row[3] if row else None}")
    session = probe(current_container, "jmap-session", address, secret)
    check(session.get("ok") and session.get("account_id") == state["stalwart_account_id"],
          "le secret initial ouvre toujours la même boîte",
          f"attendu={state['stalwart_account_id']} observé={session.get('account_id')}")

    # 2) message témoin : présence, contenu et dossier conservés
    witness = probe(current_container, "jmap-witness", address, secret, state["message_id"])
    check(bool(witness.get("found")), "message témoin toujours présent", str(witness.get("detail", "")))
    check(witness.get("subject") == state["message_subject"]
          and witness.get("preview") == state["message_preview"],
          "contenu du message témoin conservé",
          f"sujet={witness.get('subject')!r}")
    check(witness.get("folder_role") == state["message_folder"],
          "dossier du message témoin inchangé",
          f"attendu={state['message_folder']} observé={witness.get('folder_role')}")

    # 3) même brouillon, toujours marqué $draft
    draft = probe(current_container, "jmap-email", address, secret, state["draft_id"])
    check(bool(draft.get("found")), "le même brouillon est présent", f"id={state['draft_id']}")
    check("$draft" in (draft.get("keywords") or []),
          "le brouillon porte toujours l'état JMAP $draft",
          f"mots-clés={draft.get('keywords')}")

    # 4) même utilisateur : rattachement conservé et accès avec sa propre session
    link = db_one("SELECT count(*) FROM user_mailboxes WHERE user_id = %s AND mailbox_id = %s",
                  (state["user_id"], box_id))[0]
    check(link == 1, "rattachement conservé pour le même utilisateur",
          f"attendu=1 observé={link}")
    token = login(CFG["current_port"], CFG["user_email"], CFG["user_password"])
    folders = api(CFG["current_port"], f"/mail/folders?mailbox_id={box_id}", token)
    accounts = api(CFG["current_port"], "/mail/accounts", token)
    opened = folders.status_code == 200 and bool(folders.json())
    check(opened and address in accounts.text,
          "l'utilisateur ouvre la boîte via l'API Pierre (sa propre session)",
          f"folders=HTTP {folders.status_code}, comptes=HTTP {accounts.status_code}")

    # 5) dry-run sans écriture, rapprochement réel et rejeu stables
    outputs = json.loads((WORKDIR / "reconcile.json").read_text())
    check(outputs["dry_run_unchanged"], "le rapprochement en dry-run ne modifie rien")
    check(outputs["replay_unchanged"],
          "le rapprochement réel puis son rejeu conservent le même état")
    check(box_id in outputs["touched"],
          "la boîte témoin fait partie des boîtes rapprochées",
          f"rapprochées={outputs['touched']}")

    ok = sum(1 for passed, _, _ in RESULTS if passed)
    print(f"\n  {ok}/{len(RESULTS)} contrôles réussis")
    return 0 if ok == len(RESULTS) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Recette de conservation (migrations du lot).")
    parser.add_argument("--keep", action="store_true", help="Laisser les conteneurs d'API en place.")
    args = parser.parse_args()

    WORKDIR.mkdir(parents=True, exist_ok=True)
    (WORKDIR / "documents").mkdir(exist_ok=True)
    PROBE_PATH.write_text(PROBE_SOURCE)

    prelot_container, current_container = CFG["prelot_name"], CFG["current_name"]
    state: dict | None = None
    try:
        check_stack()
        app_dir, fixtures_dir = extract_previous_version()

        reset_database()
        step("Provisionnement avec la version antérieure")
        run_api_container(prelot_container, CFG["prelot_port"], app_dir, fixtures_dir)
        state = seal_previous_state(prelot_container)
        sh(["docker", "rm", "-f", prelot_container], check=False)

        apply_lot_migrations()
        run_api_container(current_container, CFG["current_port"], REPO / "services" / "api" / "app",
                          REPO / "services" / "api" / "fixtures")

        step("Rapprochement : dry-run, réel, rejeu")
        before = table_snapshot()
        dry_output, after_dry = reconcile(current_container, state["org_id"], dry_run=True)
        _, after_real = reconcile(current_container, state["org_id"], dry_run=False)
        _, after_replay = reconcile(current_container, state["org_id"], dry_run=False)
        print(f"  dry-run : {dry_output.splitlines()[-1] if dry_output else ''}")

        pre_map = {row[0]: row[3] for row in before["mailboxes"]}
        post_map = {row[0]: row[3] for row in after_real["mailboxes"]}
        outputs = {
            "dry_run_unchanged": before == after_dry,
            "replay_unchanged": after_real == after_replay,
            "touched": sorted(int(mid) for mid, account in post_map.items()
                              if pre_map.get(mid) != account),
        }
        (WORKDIR / "reconcile.json").write_text(json.dumps(outputs, ensure_ascii=False, indent=2))

        status = report(state, current_container)
    finally:
        if not args.keep:
            sh(["docker", "rm", "-f", prelot_container, current_container], check=False)
    return status


if __name__ == "__main__":
    sys.exit(main())
