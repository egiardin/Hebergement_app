#!/usr/bin/env python3
"""Recette — conservation d'une boîte à travers les migrations du lot.

Le scénario rejoue la **montée en charge** du lot, sur des services **réels**
(PostgreSQL 16 et Stalwart 1.2.4 d'une pile isolée) :

1. une boîte est créée avec la **version antérieure** du code (commit précédant
   la migration 007) sur un schéma 001→006 : un **message témoin** y est livré
   par SMTP entrant (identifié par un `Message-ID` unique), un **brouillon** y est
   enregistré par l'API, et la boîte est **attribuée** à un utilisateur ;
2. l'**état réel** de la boîte est figé (identifiants stables, compte Stalwart,
   **dossier observé** du témoin, mot-clé `$draft` du brouillon, et surtout le
   **secret d'avant migration** gardé **en mémoire** — jamais écrit sur disque) ;
3. les **migrations du lot** (007 puis 008) sont appliquées dans l'ordre
   documenté, puis le **rapprochement** (`fixtures reconcile`) est joué en
   `--dry-run`, en réel, puis **rejoué** ;
4. chacun des contrôles décrits par la recette est vérifié sur l'état observé.

**Protection des ressources existantes.** Aucune base n'est **droppée** au
démarrage. Chaque exécution tire un **identifiant unique** et n'utilise que des
ressources **propres à cette exécution** : un **nom de base** unique, des **noms
de conteneurs** uniques et un **répertoire temporaire** unique. Un **contrôle
préalable** vérifie qu'aucune de ces ressources n'est déjà occupée : si c'est le
cas, le script **s'arrête sans rien modifier**. Le **nettoyage** (y compris après
un échec **à mi-parcours**) ne retire **que** les ressources que **cette**
exécution a effectivement créées ; un contrôle préalable en échec ne déclenche
**aucune** suppression.

**Aucun secret n'est affiché.** Le wrapper de commandes n'imprime jamais les
arguments bruts : en cas d'échec il ne conserve que le **nom de l'étape**, le
**code de sortie** et un **diagnostic lisible**, d'où toute valeur sensible
(mots de passe, clé de chiffrement, secrets présents dans les URL, `stdout` ou
`stderr`) est **retirée**. `stdout` et `stderr` sont **concaténés** puis
**assainis dans leur intégralité** *avant* d'être tronqués : un secret à cheval
sur la limite de troncature est masqué **en entier**, jamais coupé en un
fragment qui échapperait au retrait. Un scénario **simulé** vérifie qu'un
**échec volontaire** portant un **secret factice** ne le laisse fuiter ni dans
la sortie ni dans la trace d'exception.

**Code de sortie.** Une **collision**, une **exception**, un **contrôle en
échec** ou une recette **réelle incomplète** (aucun contrôle Stalwart, ou un
contrôle en échec) rendent un **code non nul** : des **simulations vertes** ne
suffisent **pas** à valider un rejeu réel. Un résultat Stalwart à **0/0** est
affiché comme **« non exécuté »**. L'échec est **propagé après le nettoyage**.

La pile (PostgreSQL + Stalwart) est **supposée lancée** : le script crée une
**base dédiée** et deux conteneurs d'API éphémères (code antérieur / code
courant) sur son réseau, puis nettoie **ses** ressources. Tous les points
d'entrée sont paramétrables par variables d'environnement ; les valeurs par
défaut visent la pile de recette locale (voir `docs/PREPROD.md`).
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

# Identifiant d'exécution : rend **chaque** ressource propre à l'exécution (base,
# conteneurs, répertoire temporaire). Surchargeable pour rejouer un nom précis.
RUN_ID = os.environ.get("RECETTE_RUN_ID") or uuid.uuid4().hex[:10]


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
    "db": env("RECETTE_DB", f"recette_conservation_{RUN_ID}"),
    "network": env("RECETTE_NETWORK", "recette_default"),
    "image": env("RECETTE_API_IMAGE", "mon-hebergeur-ia-api:latest"),
    "prelot_name": env("RECETTE_PRELOT_CONTAINER", f"recette-conservation-prelot-{RUN_ID}"),
    "prelot_port": env("RECETTE_PRELOT_PORT", "18002"),
    "current_name": env("RECETTE_CURRENT_CONTAINER", f"recette-conservation-current-{RUN_ID}"),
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

WORKDIR = Path(tempfile.gettempdir()) / f"recette-conservation-{RUN_ID}"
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
import urllib.parse
import urllib.request
from email.message import EmailMessage

HOST = "stalwart"
STALWART = "urn:stalwart:jmap"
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


def jmap_set_secret(admin_user, admin_pw, account_id, new_secret):
    """Remplace le mot de passe d'un compte (session d'administration Stalwart).

    Sert au **contrôle négatif** : on simule un secret remplacé sur une boîte
    **jetable** pour prouver que le contrôle de conservation, fondé sur le
    **secret d'avant migration**, **échouerait** après une rotation.
    """
    try:
        session = _get(admin_user, admin_pw, "/jmap/session")
        admin_account = session["primaryAccounts"][STALWART]
        path = urllib.parse.urlsplit(session["apiUrl"]).path or "/jmap/"
        payload = {
            "using": ["urn:ietf:params:jmap:core", STALWART],
            "methodCalls": [["x:Account/set", {"accountId": admin_account,
                "update": {account_id: {"credentials/0/secret": new_secret}}}, "0"]],
        }
        req = urllib.request.Request(
            "http://%s:8080%s" % (HOST, path),
            data=json.dumps(payload).encode(),
            headers=dict(_basic(admin_user, admin_pw), **{"Content-Type": "application/json"}),
            method="POST",
        )
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read())
        block = result["methodResponses"][0][1]
        updated = block.get("updated") or {}
        not_updated = block.get("notUpdated") or {}
        return {"ok": account_id in updated and account_id not in not_updated}
    except Exception as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}


COMMANDS = {
    "smtp-in": lambda a: smtp_in(*a),
    "jmap-session": lambda a: jmap_session(*a),
    "jmap-witness": lambda a: jmap_witness(*a),
    "jmap-email": lambda a: jmap_email(*a),
    "jmap-count": lambda a: jmap_count(*a),
    "jmap-set-secret": lambda a: jmap_set_secret(*a),
}


if __name__ == "__main__":
    print(json.dumps(COMMANDS[sys.argv[1]](sys.argv[2:]), ensure_ascii=False))
'''


# --- Secret-retrait : aucun secret n'est imprimé ni levé dans une erreur ------------

SECRETS: set[str] = set()


def register_secret(value: str | None) -> None:
    """Mémorise une valeur sensible pour la retirer de toute sortie ultérieure."""
    if value:
        SECRETS.add(str(value))


def redact(text: object) -> str:
    """Retire de `text` toute valeur sensible connue (mots de passe, clés, URL)."""
    rendered = "" if text is None else str(text)
    for secret in sorted(SECRETS, key=len, reverse=True):
        if secret:
            rendered = rendered.replace(secret, "***")
    return rendered


def out(text: object = "") -> None:
    """Écrit sur stdout en retirant d'abord toute valeur sensible."""
    print(redact(text))


# --- Plomberie ----------------------------------------------------------------------

RESULTS: list[tuple[str, bool, str, str]] = []
CURRENT_STEP = ["?"]


class StepFailure(RuntimeError):
    """Échec d'une étape : nom d'étape, code de sortie et diagnostic **assaini**.

    Les arguments bruts ne sont **jamais** conservés : seuls le nom de l'étape,
    le code de sortie et un diagnostic **sans valeur sensible** sont exposés.
    """

    def __init__(self, step_name: str, code: int, diagnostic: str):
        self.step_name = step_name
        self.code = code
        self.diagnostic = redact(diagnostic)
        detail = f"\n{self.diagnostic}" if self.diagnostic else ""
        super().__init__(f"étape « {step_name} » échouée (code {code}){detail}")


class Collision(RuntimeError):
    """Une ressource au nom de l'exécution est déjà occupée : arrêt sans rien modifier."""


def sh(args: list[str], *, check: bool = True, stdin: str | None = None,
       timeout: int = 600, step: str | None = None):
    label = step or CURRENT_STEP[0]
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, input=stdin, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise StepFailure(label, -1, f"délai dépassé après {timeout} s") from None
    if check and proc.returncode != 0:
        # **Assainir d'abord**, tronquer ensuite : un secret à cheval sur la
        # limite de troncature est masqué **en entier**, jamais coupé en un
        # fragment qui échapperait au retrait.
        diagnostic = redact((proc.stdout or "") + (proc.stderr or ""))
        raise StepFailure(label, proc.returncode, diagnostic[-1200:])
    return proc


def check(ok: bool, label: str, extra: str = "", *, section: str = "real") -> bool:
    RESULTS.append((section, bool(ok), label, extra))
    out(f"  {'✓' if ok else '✗'} {label}" + (f" — {extra}" if extra else ""))
    return bool(ok)


def step(text: str) -> None:
    CURRENT_STEP[0] = text
    out(f"\n== {text} ==")


def dsn() -> str:
    return (
        f"postgresql://{CFG['pg_user']}:{CFG['pg_password']}"
        f"@{CFG['pg_host']}:{CFG['pg_port']}/{CFG['db']}"
    )


def db_query(sql: str, args: tuple = ()):
    try:
        with psycopg2.connect(dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
    except psycopg2.Error as exc:
        raise StepFailure("requête base", -1, str(exc)) from None


def db_one(sql: str, args: tuple = ()):
    rows = db_query(sql, args)
    return rows[0] if rows else None


def psql_db(db: str, args: list[str], *, stdin: str | None = None,
            check: bool = True, step: str | None = None):
    command = ["docker", "exec"]
    if stdin is not None:
        command.append("-i")
    command += [CFG["pg_container"], "psql", "-U", CFG["pg_user"], "-d", db, *args]
    return sh(command, stdin=stdin, check=check, step=step)


def psql(sql_text: str) -> None:
    psql_db(CFG["db"], ["-v", "ON_ERROR_STOP=1", "-q", "-f", "-"], stdin=sql_text)


def probe(container: str, *args: str) -> dict:
    proc = sh(["docker", "exec", container, "python", "/recette/probe.py", *args],
              check=False, step="sonde JMAP")
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "detail": redact((proc.stdout or "") + (proc.stderr or ""))[-400:]}


def api(port: str, path: str, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.get(f"http://localhost:{port}/api{path}", headers=headers, timeout=60)


def http_json(method: str, url: str, *, token: str | None = None,
              payload: dict | None = None, step: str) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = httpx.request(method, url, headers=headers, json=payload, timeout=60)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise StepFailure(step, exc.response.status_code, exc.response.text) from None
    except httpx.HTTPError as exc:
        raise StepFailure(step, -1, str(exc)) from None
    return response


def login(port: str, email: str, password: str) -> str:
    response = http_json(
        "POST", f"http://localhost:{port}/api/auth/login",
        payload={"email": email, "password": password}, step="connexion API",
    )
    return response.json()["access_token"]


def wait_api(port: str, name: str) -> None:
    for _ in range(90):
        try:
            if httpx.get(f"http://localhost:{port}/api/health", timeout=5).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise StepFailure("démarrage de l'API", -1, f"{name} (port {port}) indisponible")


def run_api_container(name: str, port: str, app_dir: Path | None, fixtures_dir: Path | None,
                      *, wait=wait_api) -> str:
    """Crée puis démarre un conteneur d'API, et renvoie son **ID Docker**.

    La **création** et le **démarrage** sont séparés : le conteneur est
    **enregistré dès que sa création est confirmée** (donc *avant* le contrôle de
    santé), de sorte qu'un contrôle de santé en échec le fait retirer par le
    **chemin normal** (registre de l'exécution), sans ajout manuel au registre.
    """
    mounts: list[str] = []
    if WORKDIR.exists():  # montages seulement si le répertoire de recette existe
        mounts += ["-v", f"{WORKDIR}:/recette:ro",
                   "-v", f"{WORKDIR / 'documents'}:/data/documents"]
    if app_dir is not None:
        mounts += ["-v", f"{app_dir}:/app/app:ro"]
    if fixtures_dir is not None:
        mounts += ["-v", f"{fixtures_dir}:/app/fixtures:ro"]
    created = sh([
        "docker", "create", "--name", name, "--network", CFG["network"],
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
    ], step="création de l'API")
    container_id = created.stdout.strip()
    CREATED["containers"].add(container_id)  # enregistré **avant** le contrôle de santé
    sh(["docker", "start", container_id], step="démarrage de l'API")
    wait(port, name)
    return container_id


def remove_container(container_id: str) -> None:
    if container_id in CREATED["containers"]:
        sh(["docker", "rm", "-f", container_id], check=False, step="arrêt conteneur")
        CREATED["containers"].discard(container_id)


# --- Propriété des ressources : nettoyage sélectif ---------------------------------

def new_ownership() -> dict:
    return {"databases": set(), "containers": set(), "dirs": set(), "workdir": None}


CREATED = new_ownership()


def cleanup(*, keep: bool = False) -> None:
    """Retire **uniquement** les ressources que cette exécution a créées.

    Sans `keep`, supprime les conteneurs, les répertoires et la base **créés par
    cette exécution** — jamais une ressource préexistante. Un contrôle préalable
    en échec laisse donc l'état inchangé : rien n'a été enregistré.
    """
    if keep:
        return
    for cid in sorted(CREATED["containers"], reverse=True):
        sh(["docker", "rm", "-f", cid], check=False, step="nettoyage")
    CREATED["containers"].clear()
    if CREATED["workdir"] is not None:
        shutil.rmtree(CREATED["workdir"], ignore_errors=True)
        CREATED["workdir"] = None
    for path in sorted(CREATED["dirs"], key=str, reverse=True):
        shutil.rmtree(path, ignore_errors=True)
    CREATED["dirs"].clear()
    for name in sorted(CREATED["databases"], reverse=True):
        psql_db("postgres", ["-q", "-c", f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'],
                check=False, step="nettoyage")
    CREATED["databases"].clear()


def database_exists(name: str) -> bool:
    proc = psql_db("postgres", ["-tAc", f"SELECT 1 FROM pg_database WHERE datname = '{name}'"],
                   check=False, step="contrôle base")
    return proc.returncode == 0 and proc.stdout.strip() == "1"


def table_exists(name: str, table: str) -> bool:
    proc = psql_db(name, ["-tAc", f"SELECT to_regclass('{table}') IS NOT NULL"],
                   check=False, step="contrôle base")
    return proc.returncode == 0 and proc.stdout.strip() == "t"


def container_exists(name: str) -> bool:
    proc = sh(["docker", "inspect", "-f", "{{.Id}}", name], check=False, step="contrôle conteneur")
    return proc.returncode == 0


# --- Étapes de la recette -----------------------------------------------------------

def check_stack() -> None:
    step("Vérification de la pile isolée")
    sh(["docker", "network", "inspect", CFG["network"]], step="réseau de recette")
    state = sh(["docker", "inspect", "-f", "{{.State.Health.Status}}", CFG["pg_container"]],
               step="santé PostgreSQL").stdout.strip()
    if state != "healthy":
        raise StepFailure("santé PostgreSQL", -1, f"{CFG['pg_container']} n'est pas sain ({state})")
    out(f"  réseau {CFG['network']} et {CFG['pg_container']} disponibles")


def preflight() -> None:
    """Contrôle préalable : aucune ressource de l'exécution n'est déjà occupée.

    En cas de collision, on **s'arrête** — aucune ressource n'est enregistrée
    comme créée, donc le nettoyage ne supprimera **rien**.
    """
    step("Contrôle préalable des ressources de l'exécution")
    if database_exists(CFG["db"]):
        raise Collision(f"la base « {CFG['db']} » est déjà occupée — arrêt sans la modifier")
    if WORKDIR.exists():
        raise Collision(f"le répertoire « {WORKDIR} » est déjà occupé — arrêt sans le modifier")
    for name in (CFG["prelot_name"], CFG["current_name"]):
        if container_exists(name):
            raise Collision(f"le conteneur « {name} » est déjà occupé — arrêt sans le modifier")
    out("  base, répertoire et conteneurs libres (noms propres à l'exécution)")


def prepare_workdir() -> None:
    WORKDIR.mkdir(parents=True)
    CREATED["workdir"] = WORKDIR  # enregistré **dès la création**, avant l'initialisation
    (WORKDIR / "documents").mkdir()
    PROBE_PATH.write_text(PROBE_SOURCE)


def prove_guards() -> None:
    """Scénarios **simulés** : collisions et nettoyage **sélectif**.

    Chaque témoin porte un **nom propre à l'exécution** et est **enregistré dès
    sa création confirmée** dans un registre **local** au scénario. Le nettoyage
    ne retire **que** ce registre : une ressource **préexistante** (collision)
    reste **intacte**, y compris si l'échec survient **avant** la création des
    témoins. Le nettoyage de l'exécution (`cleanup`) n'enlève, lui, que les
    ressources qu'**elle** a enregistrées.
    """
    step("Scénarios simulés — collisions et nettoyage sélectif")
    guards = new_ownership()  # registre **local** : ce que *ce scénario* a créé

    def remember(kind: str, value) -> None:
        guards[kind].add(value)

    # Témoins de collision : **noms de l'exécution** (pour déclencher le contrôle
    # préalable) — ils simulent des ressources préexistantes.
    sentinel_db, sentinel_ct, sentinel_dir = CFG["db"], CFG["prelot_name"], WORKDIR
    # Témoins auxiliaires : **noms propres** au scénario.
    owned_ct = f"recette-guards-owned-{RUN_ID}"
    foreign_ct = f"recette-guards-foreign-{RUN_ID}"
    owned_dir = Path(tempfile.gettempdir()) / f"recette-guards-owned-{RUN_ID}"
    foreign_dir = Path(tempfile.gettempdir()) / f"recette-guards-foreign-{RUN_ID}"
    try:
        # Témoins de collision, enregistrés **dès leur création confirmée**.
        psql_db("postgres", ["-v", "ON_ERROR_STOP=1", "-q",
                             "-c", f'CREATE DATABASE "{sentinel_db}" OWNER "{CFG["pg_user"]}"'],
                step="témoin base")
        remember("databases", sentinel_db)
        psql_db(sentinel_db, ["-v", "ON_ERROR_STOP=1", "-q", "-c", "CREATE TABLE temoin(id int)"],
                step="témoin base")
        sh(["docker", "create", "--name", sentinel_ct, CFG["image"], "/bin/true"],
           step="témoin conteneur")
        remember("containers", sentinel_ct)
        sentinel_dir.mkdir(parents=True)
        remember("dirs", sentinel_dir)
        (sentinel_dir / "temoin.txt").write_text("intact")

        # (1) Contrôle préalable en échec : arrêt, témoins non modifiés.
        blocked = False
        try:
            preflight()
        except Collision:
            blocked = True
        check(blocked, "collision base/conteneur/répertoire : arrêt sans modification",
              section="sim")
        check(_sentinels_intact(sentinel_db, sentinel_ct, sentinel_dir),
              "les témoins restent intacts après le contrôle en échec", section="sim")

        # (2) Nettoyage appelé alors que l'exécution n'a rien créé : aucune
        #     suppression (ni des témoins, ni d'une ressource préexistante).
        cleanup(keep=False)
        check(_sentinels_intact(sentinel_db, sentinel_ct, sentinel_dir),
              "un contrôle préalable en échec ne déclenche aucune suppression", section="sim")

        # (3) Nettoyage sélectif : seules les ressources **enregistrées** partent.
        sh(["docker", "create", "--name", owned_ct, CFG["image"], "/bin/true"],
           step="témoin owned")
        remember("containers", owned_ct)
        sh(["docker", "create", "--name", foreign_ct, CFG["image"], "/bin/true"],
           step="témoin foreign")
        remember("containers", foreign_ct)  # créé par le scénario → retiré par lui seul
        owned_dir.mkdir(parents=True)
        remember("dirs", owned_dir)
        (owned_dir / "ours.txt").write_text("x")
        foreign_dir.mkdir(parents=True)
        remember("dirs", foreign_dir)
        (foreign_dir / "foreign.txt").write_text("x")
        # Seules `owned_*` sont enregistrées **côté exécution** : `foreign_*`
        # simule une ressource qui n'appartient pas à l'exécution.
        CREATED["containers"].add(owned_ct)
        CREATED["dirs"].add(owned_dir)
        cleanup(keep=False)
        check(not container_exists(owned_ct) and container_exists(foreign_ct)
              and not owned_dir.exists() and foreign_dir.exists(),
              "nettoyage sélectif : seules les ressources créées sont retirées",
              section="sim")

        # (4) Régression — collision **précoce** : les témoins **préexistants**
        #     (conteneur et répertoire) ne sont jamais retirés par le nettoyage.
        pre_ct = f"recette-guards-preexisting-{RUN_ID}"
        pre_dir = Path(tempfile.gettempdir()) / f"recette-guards-preexisting-{RUN_ID}"
        sh(["docker", "create", "--name", pre_ct, CFG["image"], "/bin/true"],
           step="témoin préexistant")
        remember("containers", pre_ct)
        pre_dir.mkdir(parents=True)
        remember("dirs", pre_dir)
        early_blocked = False
        try:
            preflight()
        except Collision:
            early_blocked = True
        cleanup(keep=False)
        check(early_blocked and container_exists(pre_ct) and pre_dir.exists(),
              "collision précoce : conteneurs et répertoires témoins préexistants intacts",
              section="sim")

        # (5) Régression — un conteneur **réellement créé** dont le contrôle de
        #     santé échoue est retiré par le **chemin normal** (registre de
        #     l'exécution), sans ajout manuel au registre dans ce scénario.
        ghost = f"recette-guards-ghost-{RUN_ID}"

        def failing_health(port, name):
            raise StepFailure("démarrage de l'API", -1, f"{name} (santé simulée en échec)")

        health_failed = False
        try:
            run_api_container(ghost, "18009", None, None, wait=failing_health)
        except StepFailure:
            health_failed = True
        cleanup(keep=False)  # chemin normal : seules les ressources enregistrées partent
        check(health_failed and not container_exists(ghost),
              "conteneur créé dont la santé échoue : nettoyé par le chemin normal",
              section="sim")
    finally:
        # On ne retire **que** ce que le scénario a enregistré : jamais une
        # ressource préexistante dont la création n'a pas été confirmée.
        for cid in sorted(guards["containers"], reverse=True):
            sh(["docker", "rm", "-f", cid], check=False, step="retrait témoin")
        for name in sorted(guards["databases"], reverse=True):
            psql_db("postgres", ["-q", "-c", f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'],
                    check=False, step="retrait témoin")
        for path in sorted(guards["dirs"], key=str, reverse=True):
            shutil.rmtree(path, ignore_errors=True)
        if guards["workdir"] is not None:
            shutil.rmtree(guards["workdir"], ignore_errors=True)


def prove_redaction() -> None:
    """Scénario **simulé** : un échec volontaire avec un secret factice ne l'affiche pas.

    On déclenche une commande qui **échoue** en écrivant un secret **factice** sur
    `stderr` et dans une **URL**, puis on vérifie que ni le message de l'exception
    (`StepFailure`) ni son diagnostic ne contiennent ce secret : le nom de l'étape
    et le code de sortie, eux, restent lisibles. Aucun secret réel n'est en jeu.
    """
    step("Scénarios simulés — retrait des secrets des erreurs")
    fake = "faux-" + uuid.uuid4().hex
    register_secret(fake)
    leaked = f"dsn=postgresql://recette:{fake}@postgres:5432/db apikey={fake}"
    caught: StepFailure | None = None
    try:
        sh(["sh", "-c", f"printf '%s' '{leaked}' 1>&2; exit 7"], step="étape piégée")
    except StepFailure as exc:
        caught = exc
    trace = "" if caught is None else f"{caught}\n{caught.diagnostic}"
    check(caught is not None and caught.code == 7 and caught.step_name == "étape piégée",
          "un échec volontaire garde le nom de l'étape et le code de sortie",
          f"étape={caught.step_name if caught else None} code={caught.code if caught else None}",
          section="sim")
    check(caught is not None and fake not in trace,
          "le secret factice (URL, stdout, stderr) est absent de l'erreur et de la trace",
          section="sim")
    check(fake not in redact(leaked) and "***" in redact(leaked),
          "le diagnostic lisible masque la valeur sensible par ***", section="sim")

    # Longue sortie : un secret factice **à cheval** sur la limite de troncature.
    # Assainir d'abord fait disparaître le secret **en entier** — la troncature
    # ne peut donc pas laisser survivre un fragment qui échapperait au retrait.
    long_fake = "faux-" + uuid.uuid4().hex          # mot de passe factice
    register_secret(long_fake)
    after = "y" * 1190                              # repousse le secret avant la limite
    leaky = long_fake + after                       # secret au début, ~1227 caractères
    window = max(0, len(leaky) - 1200)              # début de la fenêtre tronquée (1200)
    surviving = leaky[window:len(long_fake)]        # fragment du secret qui survivait avant
    long_caught: StepFailure | None = None
    try:
        sh(["sh", "-c", f"printf '%s' '{leaky}' 1>&2; exit 5"], step="étape longue")
    except StepFailure as exc:
        long_caught = exc
    long_trace = "" if long_caught is None else f"{long_caught}\n{long_caught.diagnostic}"
    check(long_caught is not None and long_caught.code == 5
          and long_caught.step_name == "étape longue",
          "sortie longue : le nom de l'étape et le code de sortie sont conservés",
          f"étape={long_caught.step_name if long_caught else None} "
          f"code={long_caught.code if long_caught else None}", section="sim")
    check(bool(surviving) and surviving in leaky[-1200:] and surviving not in long_trace
          and long_fake not in long_trace,
          "un secret à cheval sur la troncature ne laisse aucun fragment (diagnostic et trace)",
          f"fragment retiré={len(surviving)} caractères", section="sim")


def _sentinels_intact(db: str, ct: str, path: Path) -> bool:
    try:
        table = table_exists(db, "temoin")
        marker = (path / "temoin.txt").read_text() == "intact"
    except OSError:
        return False
    return database_exists(db) and table and container_exists(ct) and marker


def extract_previous_version() -> tuple[Path, Path]:
    step("Extraction du code antérieur au lot")
    root = WORKDIR / "prelot"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    archive = WORKDIR / "prelot.tar"
    sh(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(archive), CFG["prev_sha"],
        "services/api/app", "services/api/fixtures"], step="extraction du code antérieur")
    sh(["tar", "-x", "-f", str(archive), "-C", str(root)], step="extraction du code antérieur")
    app_dir = root / "services" / "api" / "app"
    fixtures_dir = root / "services" / "api" / "fixtures"
    if not (app_dir / "main.py").exists():
        raise StepFailure("extraction du code antérieur", -1, "code antérieur introuvable")
    out(f"  commit {CFG['prev_sha'][:12]} extrait dans {root}")
    return app_dir, fixtures_dir


def create_database() -> None:
    step("Base de recette (schéma 001→006)")
    if database_exists(CFG["db"]):
        raise Collision(f"la base « {CFG['db']} » est déjà occupée — arrêt sans la modifier")
    psql_db("postgres", ["-v", "ON_ERROR_STOP=1", "-q",
                         "-c", f'CREATE DATABASE "{CFG["db"]}" OWNER "{CFG["pg_user"]}"'],
            step="création de la base")
    CREATED["databases"].add(CFG["db"])  # enregistré **dès la création**, avant l'initialisation
    psql((REPO / "db" / "init.sql").read_text())
    migrations = sorted((REPO / "services" / "api" / "migrations").glob("0*.sql"))
    applied = []
    for migration in migrations:
        if int(migration.name[:3]) > 6:
            continue
        psql(migration.read_text())
        applied.append(migration.name)
    out(f"  {len(applied)} migrations appliquées : {', '.join(applied)}")


def apply_lot_migrations() -> list[str]:
    step("Migrations du lot (ordre documenté)")
    applied = []
    for name in ("007_mailbox_operations.sql", "008_mailbox_permission_reference.sql"):
        psql((REPO / "services" / "api" / "migrations" / name).read_text())
        applied.append(name)
        out(f"  {name} appliquée")
    return applied


def seal_previous_state(prelot_container: str) -> tuple[dict, str]:
    """Fige l'état de la boîte témoin **avant** les migrations 007/008.

    Renvoie l'état observé **et** le **secret d'avant migration**, gardé **en
    mémoire** (jamais écrit dans un fichier de recette ni dans un journal) pour
    servir de référence au contrôle de conservation.
    """
    step("État réel de la boîte avant migrations")
    sh(["docker", "exec", prelot_container, "python", "-m", "fixtures", "prepare"],
       step="provisionnement (version antérieure)")
    org_id = db_one("SELECT id FROM organizations WHERE domain = %s", (CFG["domain"],))[0]
    user_id = db_one("SELECT id FROM users WHERE email = %s", (CFG["user_email"],))[0]
    admin_token = login(CFG["prelot_port"], CFG["admin_email"], CFG["admin_password"])

    local_part = "conservation" + uuid.uuid4().hex[:8]
    address = f"{local_part}@{CFG['domain']}"
    out(f"  boîte dédiée : {address}")

    sh(["docker", "exec", prelot_container, "python", "-m", "fixtures", "mailboxes",
        "--domain", CFG["domain"], "--mailboxes", f"{local_part}:Conservation"],
       step="création de la boîte témoin")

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
    http_json("PUT", f"http://localhost:{CFG['prelot_port']}/api/admin/users/{user_id}/org-role",
              token=admin_token, payload={"org_role": "admin"}, step="rôle de la direction")
    http_json("PUT", f"http://localhost:{CFG['prelot_port']}/api/admin/users/{user_id}/mailboxes",
              token=admin_token, payload={"mailbox_ids": granted}, step="attribution de la boîte")

    secret = Fernet(CFG["mail_key"].encode()).decrypt(
        db_one("SELECT credentials_encrypted FROM mailboxes WHERE id = %s", (box_id,))[0].encode()
    ).decode()
    register_secret(secret)  # secret d'avant migration : jamais imprimé
    token = login(CFG["prelot_port"], CFG["user_email"], CFG["user_password"])

    # Message témoin : identifié par un Message-ID unique, attendu jusqu'à sa remise.
    message_id = f"<conservation-{uuid.uuid4().hex}@pierre.localhost>"
    subject = f"Conservation {uuid.uuid4().hex[:8]}"
    sent = probe(prelot_container, "smtp-in", address, subject, "Message témoin d'avant le lot", message_id)
    assert sent.get("ok"), f"livraison SMTP refusée : {redact(sent)}"
    witness = {}
    for _ in range(40):
        witness = probe(prelot_container, "jmap-witness", address, secret, message_id)
        if witness.get("found"):
            break
        time.sleep(1)
    assert witness.get("found"), f"le message témoin n'est pas remis : {redact(witness)}"

    # Brouillon enregistré par l'API Pierre (la boîte doit être attribuée avant).
    draft_subject = f"Brouillon {uuid.uuid4().hex[:8]}"
    draft = http_json(
        "POST", f"http://localhost:{CFG['prelot_port']}/api/mail/drafts", token=token,
        payload={"mailbox_id": box_id, "to": [f"contact@{CFG['domain']}"],
                 "subject": draft_subject, "html_body": "<p>Brouillon d'avant le lot</p>"},
        step="enregistrement du brouillon",
    )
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
    out(f"  compte Stalwart prouvé : {account.get('account_id')}")
    out(f"  témoin observé dans : {witness.get('folder_role')}")
    out(f"  brouillon {draft_id} mots-clés : {draft_state.get('keywords')}")
    assert "$draft" in (draft_state.get("keywords") or []), "le brouillon ne porte pas $draft avant le lot"
    return state_json, secret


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
    proc = sh(args, step="rapprochement (fixtures reconcile)")
    return proc.stdout.strip(), table_snapshot()


def prove_secret_replacement(current_container: str) -> None:
    """Contrôle **négatif** : un secret remplacé doit faire **échouer** la recette.

    On simule le remplacement du secret d'une boîte **jetable** : le **nouveau**
    secret ouvre le **même** compte distant, mais le **secret initial** ne l'ouvre
    plus. Le contrôle de conservation, fondé sur le **secret d'avant migration**,
    échouerait donc — c'est ce qu'on vérifie ici, sans toucher la boîte témoin.
    """
    step("Scénarios simulés — secret remplacé (contrôle négatif)")
    admin_user, _, admin_pw = CFG["recovery_admin"].partition(":")
    local_part = "negatif" + uuid.uuid4().hex[:8]
    address = f"{local_part}@{CFG['domain']}"

    sh(["docker", "exec", current_container, "python", "-m", "fixtures", "mailboxes",
        "--domain", CFG["domain"], "--mailboxes", f"{local_part}:Négatif"],
       step="création de la boîte jetable")

    row = db_one("SELECT id, credentials_encrypted FROM mailboxes WHERE address = %s", (address,))
    old_secret = Fernet(CFG["mail_key"].encode()).decrypt(row[1].encode()).decode()
    register_secret(old_secret)
    new_secret = "Rot" + uuid.uuid4().hex + "!"
    register_secret(new_secret)

    opened = probe(current_container, "jmap-session", address, old_secret)
    account_id = opened.get("account_id")
    check(opened.get("ok") and account_id,
          "boîte jetable : le secret initial ouvre le compte", section="sim")

    rotated = probe(current_container, "jmap-set-secret", admin_user, admin_pw, account_id, new_secret)
    check(rotated.get("ok"), "simulation : le secret du compte est remplacé", section="sim")

    with_new = probe(current_container, "jmap-session", address, new_secret)
    with_old = probe(current_container, "jmap-session", address, old_secret)
    check(with_new.get("account_id") == account_id,
          "le nouveau secret ouvre le même compte", section="sim")
    check(not with_old.get("ok") or with_old.get("account_id") != account_id,
          "le secret initial n'ouvre plus : la recette échouerait (détection correcte)",
          section="sim")


def report(state: dict, initial_secret: str, current_container: str) -> None:
    step("Contrôles de conservation (Stalwart réel)")
    address = state["address"]
    box_id = state["box_id"]

    # 1) même boîte, même compte Stalwart, et surtout le **secret d'avant
    #    migration** qui ouvre encore le **même** compte distant.
    row = db_one("SELECT id, address, state, stalwart_account_id FROM mailboxes WHERE id = %s", (box_id,))
    check(row is not None and row[1] == address and row[2] == "active",
          "même boîte (id et adresse), active après rapprochement",
          f"id={row[0] if row else None} état={row[2] if row else None}")
    check(row is not None and row[3] == state["stalwart_account_id"],
          "boîte rattachée au même compte Stalwart",
          f"attendu={state['stalwart_account_id']} observé={row[3] if row else None}")
    session = probe(current_container, "jmap-session", address, initial_secret)
    check(session.get("ok") and session.get("account_id") == state["stalwart_account_id"],
          "le secret d'avant migration ouvre toujours le même compte",
          f"attendu={state['stalwart_account_id']} observé={session.get('account_id')}")

    # Le contrôle porte sur le secret **initial** : relire le secret courant en
    # base ne prouverait rien. On vérifie en plus qu'il n'a pas été réécrit.
    stored = Fernet(CFG["mail_key"].encode()).decrypt(
        db_one("SELECT credentials_encrypted FROM mailboxes WHERE id = %s", (box_id,))[0].encode()
    ).decode()
    register_secret(stored)
    check(stored == initial_secret,
          "le secret enregistré en base est resté identique à celui d'avant migration")

    # 2) message témoin : présence, contenu et dossier conservés (lu avec le
    #    secret d'avant migration).
    witness = probe(current_container, "jmap-witness", address, initial_secret, state["message_id"])
    check(bool(witness.get("found")), "message témoin toujours présent", str(witness.get("detail", "")))
    check(witness.get("subject") == state["message_subject"]
          and witness.get("preview") == state["message_preview"],
          "contenu du message témoin conservé",
          f"sujet={witness.get('subject')!r}")
    check(witness.get("folder_role") == state["message_folder"],
          "dossier du message témoin inchangé",
          f"attendu={state['message_folder']} observé={witness.get('folder_role')}")

    # 3) même brouillon, toujours marqué $draft
    draft = probe(current_container, "jmap-email", address, initial_secret, state["draft_id"])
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


def run_reconciliation(state: dict, current_container: str) -> None:
    step("Rapprochement : dry-run, réel, rejeu")
    before = table_snapshot()
    dry_output, after_dry = reconcile(current_container, state["org_id"], dry_run=True)
    _, after_real = reconcile(current_container, state["org_id"], dry_run=False)
    _, after_replay = reconcile(current_container, state["org_id"], dry_run=False)
    out(f"  dry-run : {dry_output.splitlines()[-1] if dry_output else ''}")

    pre_map = {row[0]: row[3] for row in before["mailboxes"]}
    post_map = {row[0]: row[3] for row in after_real["mailboxes"]}
    outputs = {
        "dry_run_unchanged": before == after_dry,
        "replay_unchanged": after_real == after_replay,
        "touched": sorted(int(mid) for mid, account in post_map.items()
                          if pre_map.get(mid) != account),
    }
    (WORKDIR / "reconcile.json").write_text(json.dumps(outputs, ensure_ascii=False, indent=2))


def real_summary(real_ok: int, real_n: int) -> tuple[str, str]:
    """Bilan Stalwart réel : « non exécuté » quand aucun contrôle n'a tourné (0/0)."""
    label = "Stalwart réel (conservation de la boîte témoin)"
    if real_n == 0:
        return label, "non exécuté"
    return label, f"{real_ok}/{real_n}"


def exit_status(run_failed: bool) -> int:
    """Code de sortie : **non nul** dès que la recette est interrompue ou incomplète.

    Une collision, une exception (`run_failed`), un contrôle en échec ou une
    recette **réelle incomplète** (aucun contrôle Stalwart, ou un contrôle en
    échec) donnent un code non nul : des **simulations vertes ne suffisent pas**
    à valider un rejeu réel.
    """
    real_checks = [ok for section, ok, _, _ in RESULTS if section == "real"]
    any_failed = any(not ok for _, ok, _, _ in RESULTS)
    if run_failed or any_failed or not real_checks or not all(real_checks):
        return 1
    return 0


def print_summaries(*, run_failed: bool = False) -> int:
    step("Résultats")
    sim_ok = sum(1 for section, ok, _, _ in RESULTS if section == "sim" and ok)
    sim_n = sum(1 for section, _, _, _ in RESULTS if section == "sim")
    real_ok = sum(1 for section, ok, _, _ in RESULTS if section == "real" and ok)
    real_n = sum(1 for section, _, _, _ in RESULTS if section == "real")
    label, value = real_summary(real_ok, real_n)
    out(f"  Scénarios simulés (panne / collision / secret remplacé) : {sim_ok}/{sim_n}")
    out(f"  {label:<52}: {value}")
    failed = [name for _, ok, name, _ in RESULTS if not ok]
    if failed:
        out("  ✗ contrôles en échec :")
        for name in failed:
            out(f"      - {name}")
    if run_failed:
        out("  ✗ recette interrompue : le rejeu réel n'est pas validé")
    elif real_n == 0:
        out("  ✗ aucun contrôle Stalwart réel : des simulations vertes ne valident pas le rejeu")
    return exit_status(run_failed)


def prove_exit_codes() -> None:
    """Scénarios **simulés** : code de sortie non nul et bilan « non exécuté ».

    On vérifie la logique de sortie de `main()` : un échec (collision,
    exception) rend un code **non nul**, des **simulations vertes seules** ne
    suffisent pas (aucun contrôle Stalwart ⇒ **code non nul**, bilan affiché
    « **non exécuté** »), et l'ensemble vert (simulé + réel) rend un code nul.
    """
    step("Scénarios simulés — code de sortie et bilan")
    saved = list(RESULTS)
    try:
        RESULTS.clear()
        RESULTS.append(("sim", True, "simulation verte", ""))
        green_only = exit_status(run_failed=False)          # attendu : non nul
        RESULTS.append(("real", True, "contrôle réel vert", ""))
        full_green = exit_status(run_failed=False)          # attendu : nul
        RESULTS.clear()
        RESULTS.append(("sim", True, "simulation verte", ""))
        interrupted = exit_status(run_failed=True)          # attendu : non nul
        RESULTS.append(("real", False, "contrôle réel en échec", ""))
        real_failed = exit_status(run_failed=False)         # attendu : non nul
    finally:
        RESULTS[:] = saved
    label, value = real_summary(0, 0)
    check(green_only != 0,
          "échec au contrôle préalable (simulations vertes seules) : code non nul",
          section="sim")
    check(interrupted != 0,
          "recette interrompue après simulations vertes : code non nul", section="sim")
    check(real_failed != 0,
          "contrôle Stalwart réel en échec : code non nul", section="sim")
    check(full_green == 0,
          "simulations vertes et contrôles réels verts : code nul", section="sim")
    check(value == "non exécuté",
          "un résultat Stalwart à 0/0 est affiché comme « non exécuté »",
          f"{label} = {value}", section="sim")


def run(args: argparse.Namespace) -> None:
    check_stack()
    prove_guards()
    prove_redaction()
    prove_exit_codes()

    prelot_container, current_container = CFG["prelot_name"], CFG["current_name"]
    preflight()
    prepare_workdir()

    create_database()
    app_dir, fixtures_dir = extract_previous_version()

    step("Provisionnement avec la version antérieure")
    prelot_id = run_api_container(prelot_container, CFG["prelot_port"], app_dir, fixtures_dir)
    state, initial_secret = seal_previous_state(prelot_container)
    remove_container(prelot_id)

    apply_lot_migrations()
    run_api_container(current_container, CFG["current_port"],
                      REPO / "services" / "api" / "app",
                      REPO / "services" / "api" / "fixtures")

    run_reconciliation(state, current_container)
    prove_secret_replacement(current_container)
    report(state, initial_secret, current_container)


def main() -> int:
    parser = argparse.ArgumentParser(description="Recette de conservation (migrations du lot).")
    parser.add_argument("--keep", action="store_true",
                        help="Laisser en place les ressources créées (conteneurs, base, répertoire).")
    args = parser.parse_args()

    # Valeurs sensibles : jamais affichées, ni dans une erreur, ni dans une trace.
    for key in ("pg_password", "mail_key", "jwt_secret", "admin_password",
                "user_password", "mailbox_password"):
        register_secret(CFG[key])
    register_secret(CFG["recovery_admin"])
    if ":" in CFG["recovery_admin"]:
        register_secret(CFG["recovery_admin"].split(":", 1)[1])

    # L'échec est **mémorisé** puis **propagé après le nettoyage** : collision,
    # exception ou contrôle en échec ⇒ code non nul.
    failed = False
    try:
        run(args)
    except (Collision, StepFailure) as exc:
        out(f"✗ {exc}")
        failed = True
    except Exception as exc:  # diagnostic lisible, sans valeur sensible
        out(f"✗ échec inattendu ({type(exc).__name__}) : {redact(exc)}")
        failed = True
    finally:
        cleanup(keep=args.keep)
    return print_summaries(run_failed=failed)


if __name__ == "__main__":
    sys.exit(main())
