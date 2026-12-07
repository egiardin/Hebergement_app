#!/usr/bin/env python3
r"""Rend et archive un PDF. Sortie standard : la ligne documents au format JSON.

Dépendances : Python 3.10+, Jinja2, WeasyPrint 70, psycopg2, Pango.
Variables : DATABASE_URL (DSN PostgreSQL), DM_SANS_FONT (police variable
DM Sans Regular, fichier local TTF ou WOFF2 couvrant les caractères latins).
Le worker et l'API partagent /data/documents avec des droits de lecture
pour l'API et des droits d'écriture pour le worker.

Exemples :
    python pdf_worker.py weekly_report 12 geo.json --monday 2026-12-07
    python pdf_worker.py invoice 12 facture.json

Le JSON GEO reprend GET /api/analytics/summary (domain, days=7, kpi,
by_bot, timeline, top_pages, alerts_404, geo_files) et contient en plus
period_start et period_end (inclusives). Les agrégats doivent porter sur
la semaine du lundi au dimanche dans le fuseau Europe/Paris. Sans
--monday, la date de référence est le dernier lundi de ce fuseau.

Exemple de JSON facture B2B (valeurs illustratives) :
{
  "number": "2026-0001", "plan": "heberge",
  "period_start": "2026-11-01", "issued_on": "2026-12-01",
  "due_on": "2026-12-31", "unit_ht_cents": 9900,
  "vat_regime": "standard", "vat_rate_bps": 2000, "late_rate_bps": 1500,
  "payment_instructions": "Virement selon les coordonnées convenues.",
  "seller": {"name": "Prestataire Exemple", "address": "1 rue Exemple\n75001 Paris",
             "siren": "123456789", "legal_form": "SAS", "capital_cents": 100000,
             "registry": "RCS Paris", "vat_number": "FR00123456789"},
  "customer": {"name": "Client Exemple", "address": "2 rue Exemple\n69001 Lyon",
               "siren": "987654321"}
}
Le numéro provient du système de facturation. plan vaut heberge ou analyse.
Pour une franchise en base, fournir vat_regime="franchise" et un taux de 0.
Champs facultatifs : discount_cents, service_on (fin du mois par défaut),
purchase_order, status (pending par défaut ou paid), early_payment_discount,
vat_on_debits, ainsi que billing_address et vat_number dans les identités.
Pour un prestataire individuel, fournir legal_form="EI" et son nom complet.
Utiliser "-" comme chemin JSON pour lire depuis l'entrée standard.
"""

import argparse
import calendar
import hashlib
import json
import os
import re
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import psycopg2
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError, select_autoescape
from psycopg2.extras import RealDictCursor
from weasyprint import HTML
from weasyprint.text.fonts import FontConfiguration


DOCUMENTS_ROOT = Path("/data/documents")
INT_MAX = 2_147_483_647
PLAN_LABELS = {"heberge": "Pierre Héberge", "analyse": "Pierre Analyse"}
RETURN_COLUMNS = """
    id, org_id, doc_type, title, period_start, period_end,
    file_path, amount_cents, status, created_at
"""


def fr_date(value):
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return value.strftime("%d/%m/%Y")


def fr_number(value):
    if value is None:
        return "—"
    spec = ",f" if isinstance(value, Decimal) else ","
    return format(value, spec).replace(",", "\u202f").replace(".", ",")


def eur(cents):
    euros, remainder = divmod(cents, 100)
    return f"{fr_number(euros)},{remainder:02d}\u00a0€"


TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent / "templates"),
    autoescape=select_autoescape(("html",)),
    undefined=StrictUndefined,
)
TEMPLATES.filters.update(
    fr_date=fr_date, fr_number=fr_number, eur=eur,
    percent=lambda bps: f"{fr_number(Decimal(bps).scaleb(-2).normalize())}\u00a0%",
)


def required_text(value, field):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} doit être un texte non vide.")
    return value.strip()


def integer(value, field, minimum=0, maximum=INT_MAX):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} doit être un entier entre {minimum} et {maximum}.")
    return value


def iso_date(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"{field} attend une date AAAA-MM-JJ.")
    return date.fromisoformat(value)


def weekly_context(payload, org, monday):
    if monday is None:
        today = datetime.now(ZoneInfo("Europe/Paris")).date()
        monday = today - timedelta(days=today.weekday())
    if monday.weekday() != 0:
        raise ValueError("--monday doit désigner un lundi.")
    start, end = monday - timedelta(days=7), monday - timedelta(days=1)
    if (payload["domain"] != org["domain"] or payload["days"] != 7
            or iso_date(payload["period_start"], "period_start") != start
            or iso_date(payload["period_end"], "period_end") != end):
        raise ValueError("Le domaine et la période du JSON doivent correspondre à la semaine et à l'organisation.")

    timeline = payload["timeline"]
    days = [iso_date(row["day"], "timeline.day") for row in timeline]
    if len(set(days)) != len(days) or any(not start <= day <= end for day in days):
        raise ValueError("La série quotidienne contient un doublon ou un jour hors période.")
    for field in ("top_pages", "alerts_404"):
        if any(row["domain"] != org["domain"] for row in payload[field]):
            raise ValueError(f"{field} contient un autre domaine.")

    score = payload["kpi"]["geo_score"]
    if score is not None:
        integer(score, "kpi.geo_score", maximum=100)
    week = start.isocalendar().week
    return {
        "title": f"Bilan semaine {week:02d}",
        "org": org, "week": f"{week:02d}", "period_start": start, "period_end": end,
        "analytics": {**payload, "timeline": sorted(timeline, key=lambda row: row["day"])},
        "amount_cents": None, "status": "ready",
    }


def invoice_party(data, label):
    party = dict(data)
    for field in ("name", "address", "siren"):
        party[field] = required_text(party[field], f"{label}.{field}")
    if not re.fullmatch(r"[0-9]{9}", party["siren"]):
        raise ValueError(f"{label}.siren doit contenir 9 chiffres.")
    for field in ("billing_address", "vat_number", "registry"):
        if party.get(field) is not None:
            party[field] = required_text(party[field], f"{label}.{field}")
    return party


def invoice_context(payload):
    number = required_text(payload["number"], "number")
    if len(number) > 80 or any(ord(char) < 32 for char in number):
        raise ValueError("Numéro de facture invalide.")
    plan = required_text(payload["plan"], "plan")
    if plan not in PLAN_LABELS:
        raise ValueError("plan doit valoir heberge ou analyse.")

    start = iso_date(payload["period_start"], "period_start")
    if start.day != 1:
        raise ValueError("period_start doit être le premier jour du mois facturé.")
    end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
    issued_on = iso_date(payload["issued_on"], "issued_on")
    due_on = iso_date(payload["due_on"], "due_on")
    service_on = iso_date(payload.get("service_on", end.isoformat()), "service_on")
    if due_on < issued_on:
        raise ValueError("L'échéance précède la date d'émission.")

    seller = invoice_party(payload["seller"], "seller")
    customer = invoice_party(payload["customer"], "customer")
    seller["legal_form"] = required_text(seller["legal_form"], "seller.legal_form")
    if seller["legal_form"] != "EI":
        seller["capital_cents"] = integer(seller["capital_cents"], "seller.capital_cents", maximum=10**16)

    regime = payload["vat_regime"]
    if regime not in ("standard", "franchise"):
        raise ValueError("vat_regime doit valoir standard ou franchise.")
    franchise = regime == "franchise"
    rate = integer(payload.get("vat_rate_bps", 0), "vat_rate_bps", maximum=10_000)
    if franchise and rate != 0:
        raise ValueError("Le taux doit être nul en franchise en base.")
    if not franchise and (not rate or not seller.get("vat_number")):
        raise ValueError("Le régime standard exige un taux et le numéro de TVA du prestataire.")
    vat_on_debits = payload.get("vat_on_debits", False)
    if type(vat_on_debits) is not bool or (franchise and vat_on_debits):
        raise ValueError("Option de TVA sur les débits invalide pour ce régime.")

    unit_ht = integer(payload["unit_ht_cents"], "unit_ht_cents")
    discount = integer(payload.get("discount_cents", 0), "discount_cents", maximum=unit_ht)
    total_ht = unit_ht - discount
    vat = (total_ht * rate + 5_000) // 10_000  # Arrondi au centime, demi-centime vers le haut.
    total = integer(total_ht + vat, "total TTC en centimes")
    status = payload.get("status", "pending")
    if status not in ("pending", "paid"):
        raise ValueError("status doit valoir pending ou paid.")

    return {
        "title": f"Facture {number}", "number": number, "plan_label": PLAN_LABELS[plan],
        "period_start": start, "period_end": end,
        "issued_on": issued_on, "due_on": due_on, "service_on": service_on,
        "seller": seller, "customer": customer, "purchase_order": payload.get("purchase_order"),
        "franchise": franchise, "vat_on_debits": vat_on_debits, "vat_rate_bps": rate,
        "unit_ht_cents": unit_ht, "discount_cents": discount, "total_ht_cents": total_ht,
        "vat_cents": vat, "amount_cents": total, "status": status,
        "late_rate_bps": integer(payload["late_rate_bps"], "late_rate_bps", minimum=1),
        "payment_instructions": required_text(payload["payment_instructions"], "payment_instructions"),
        "early_payment_discount": required_text(
            payload.get("early_payment_discount", "Néant"), "early_payment_discount"
        ),
    }


def publish_pdf(destination, doc_type, context):
    font = Path(os.environ["DM_SANS_FONT"]).expanduser().resolve(strict=True)
    if not font.is_file():
        raise ValueError("DM_SANS_FONT doit désigner un fichier de police variable DM Sans.")

    html = TEMPLATES.get_template(f"{doc_type}.html").render(**context, font_uri=font.as_uri())
    destination.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, prefix=".pdf-", delete=False) as output:
        temporary = Path(output.name)
        try:
            fonts = FontConfiguration()
            HTML(string=html).write_pdf(output, font_config=fonts)
            output.flush()
            os.fchmod(output.fileno(), 0o640)
            os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    for directory in (destination.parent, destination.parent.parent):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def archive_document(conn, doc_type, org_id, payload, monday=None):
    if doc_type not in ("weekly_report", "invoice"):
        raise ValueError("Type de document inconnu.")
    integer(org_id, "org_id", minimum=1)
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute("SELECT id, name, domain FROM organizations WHERE id = %s FOR KEY SHARE", (org_id,))
        org = cursor.fetchone()
        if org is None:
            raise ValueError(f"Organisation {org_id} introuvable.")

        if doc_type == "weekly_report":
            context = weekly_context(payload, org, monday)
            key = f"{org_id}:{context['period_start'].isoformat()}"
            condition = "org_id = %s AND period_start = %s AND period_end = %s"
            parameters = (org_id, context["period_start"], context["period_end"])
        else:
            context = invoice_context(payload)
            key = context["number"]
            condition = "title = %s"
            parameters = (context["title"],)

        # Verrou par document, partagé entre les workers dans la même base.
        lock_key = f"pierre:documents:{doc_type}:{key}"
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_key,))
        cursor.execute(
            f"SELECT {RETURN_COLUMNS} FROM documents WHERE doc_type = %s AND {condition} ORDER BY id LIMIT 1",
            (doc_type, *parameters),
        )
        existing = cursor.fetchone()
        if existing:
            fields = ("period_start", "period_end", "amount_cents")
            if existing["org_id"] != org_id or any(existing[field] != context[field] for field in fields):
                raise ValueError("Ce numéro de facture existe avec d'autres données d'archivage.")
            if not Path(existing["file_path"]).is_file():
                raise FileNotFoundError(f"Le PDF du document {existing['id']} est introuvable.")
            return dict(existing)

        digest = hashlib.sha256(lock_key.encode("utf-8")).hexdigest()
        destination = DOCUMENTS_ROOT / str(org_id) / f"{doc_type}-{digest}.pdf"
        cursor.execute(
            f"""
            INSERT INTO documents
                (org_id, doc_type, title, period_start, period_end, file_path, amount_cents, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {RETURN_COLUMNS}
            """,
            (org_id, doc_type, context["title"], context["period_start"], context["period_end"],
             str(destination), context["amount_cents"], context["status"]),
        )
        document = dict(cursor.fetchone())
        # En cas de commit incertain, conserver le PDF. Une relance retrouve
        # la ligne validée ou remplace le fichier orphelin au même emplacement.
        publish_pdf(destination, doc_type, context)
        return document


def main():
    parser = argparse.ArgumentParser(description="Générer et archiver un PDF Pierre Workspace.")
    parser.add_argument("doc_type", choices=("weekly_report", "invoice"))
    parser.add_argument("org_id", type=int)
    parser.add_argument("json_input", help="Chemin du fichier JSON, ou - pour lire sur stdin")
    parser.add_argument("--monday", metavar="AAAA-MM-JJ", help="Lundi de référence du bilan GEO")
    args = parser.parse_args()
    if args.monday is not None and args.doc_type != "weekly_report":
        parser.error("--monday s'applique au bilan hebdomadaire.")

    try:
        if args.json_input == "-":
            payload = json.load(sys.stdin, parse_float=Decimal)
        else:
            with Path(args.json_input).open(encoding="utf-8") as source:
                payload = json.load(source, parse_float=Decimal)
        if not isinstance(payload, dict):
            raise ValueError("Le JSON doit contenir un objet.")
        monday = iso_date(args.monday, "--monday") if args.monday is not None else None
        with closing(psycopg2.connect(os.environ["DATABASE_URL"])) as conn:
            conn.set_session(isolation_level="READ COMMITTED", autocommit=False)
            result = archive_document(conn, args.doc_type, args.org_id, payload, monday)
    except psycopg2.Error as error:
        print(f"Erreur PostgreSQL ({error.pgcode or 'connexion'}).", file=sys.stderr)
        return 1
    except (KeyError, OSError, TypeError, ValueError, TemplateError) as error:
        print(f"Échec de l'archivage : {error}", file=sys.stderr)
        return 1

    print(json.dumps(result, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())