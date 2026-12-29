"""CLI des fixtures de la messagerie (tâche T02).

Depuis `services/api` :

    python -m fixtures prepare           # provisionne PG + Stalwart (idempotent)
    python -m fixtures prepare --reset   # repart de zéro avant de provisionner
    python -m fixtures corpus            # purge puis remplit le corpus de test
    python -m fixtures corpus --bulk 200 # ajoute un lot volumineux à la demande
    python -m fixtures reset             # prepare --reset puis corpus
    python -m fixtures pilot             # provisionne le pilote public (hôtel fictif)
    python -m fixtures admin             # rattache le super-admin déployé à l'org Pierre
    python -m fixtures mailboxes --domain hotel-pilote.pierre-ai.fr \
        --mailboxes "seminaires:Séminaires"   # ajoute des boîtes à un hôtel existant
    python -m fixtures reconcile --domain hotel-pilote.pierre-ai.fr
    python -m fixtures reconcile --org-id 2 --dry-run

`prepare`/`corpus`/`reset` alimentent le **jeu de démonstration local** ;
`pilot` provisionne la **pile publique** (hôtel fictif + super-admin Pierre) avec
des identifiants propres au pilote exigés (voir `fixtures.settings.pilot_env`) et
sans jamais réécrire un mot de passe existant. `admin` **rattache le login
déployé** du super-admin à l'**organisation Pierre** et à **sa** boîte explicite
(commande séparée, rejouable : aucun rattachement automatique, mot de passe, rôle
et boîtes préservés). `mailboxes` **ajoute** des boîtes à un hôtel déjà préparé
(rejouable, sans doublon, **sans ouvrir de droit**) : une boîte ajoutée devient
disponible pour attribution depuis Pierre. `reconcile` **rétablit la preuve**
de rattachement (`stalwart_account_id`) des boîtes créées **avant** la migration
007 : il ouvre une session avec le **secret prévu** de chaque boîte, enregistre
l'identifiant **seulement s'il est prouvé**, et **signale** les boîtes ambiguës
**sans les modifier** — rejouable, `--dry-run` pour simuler, `--domain`/`--org-id`
pour borner le périmètre.

Les identifiants sont lus dans l'environnement (voir `fixtures.settings`) : aucun secret
n'est codé en dur, et la chaîne de connexion PostgreSQL est **masquée** dans les traces.
"""

from __future__ import annotations

import argparse
import asyncio

import httpx
import psycopg2

from app.services.stalwart_admin import StalwartAdmin

from . import corpus, dataset, mailboxes, pilot, settings

DESCRIPTION = "Jeu de données reproductible de la messagerie Pierre Workspace (T02)."


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixtures", description=DESCRIPTION)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="Provisionne PostgreSQL et Stalwart.")
    prepare.add_argument(
        "--reset", action="store_true", help="Supprime les comptes du jeu avant de provisionner."
    )

    seed_corpus = subparsers.add_parser("corpus", help="Purge puis remplit le corpus de courrier.")
    seed_corpus.add_argument(
        "--bulk", type=int, default=0, metavar="N", help="Ajoute N messages au lot volumineux."
    )

    subparsers.add_parser("reset", help="Réinitialise tout puis remplit le corpus.")
    subparsers.add_parser(
        "pilot", help="Provisionne le pilote public (hôtel fictif) — identifiants requis."
    )
    subparsers.add_parser(
        "admin",
        help="Rattache le super-admin déployé à l'organisation Pierre — identifiants requis.",
    )

    add_mailboxes = subparsers.add_parser(
        "mailboxes",
        help="Ajoute des boîtes (idempotent) à un hôtel déjà préparé — sans ouvrir de droit.",
    )
    add_mailboxes.add_argument(
        "--domain",
        required=True,
        help="Domaine de l'hôtel déjà préparé (ex. hotel-pilote.pierre-ai.fr).",
    )
    add_mailboxes.add_argument(
        "--mailboxes",
        required=True,
        help="Liste « adresse[:Nom affiché], ... » (le domaine de l'hôtel est appliqué).",
    )

    reconcile = subparsers.add_parser(
        "reconcile",
        help="Rapproche les boîtes déjà en service (preuve Stalwart manquante) — rejouable.",
    )
    reconcile.add_argument(
        "--domain",
        help="Domaine de l'hôtel à rapprocher (ex. hotel-pilote.pierre-ai.fr).",
    )
    reconcile.add_argument(
        "--org-id",
        type=int,
        help="Identifiant d'organisation à rapprocher (alternative à --domain).",
    )
    reconcile.add_argument(
        "--dry-run",
        action="store_true",
        help="Montre ce qui serait fait sans rien écrire.",
    )
    return parser


def _admin(http: httpx.AsyncClient) -> StalwartAdmin:
    user, password = settings.recovery_credentials()
    return StalwartAdmin(http, user, password, settings.ADMIN_SESSION_URL)


def _reconcile_summary(report: dict) -> str:
    """Bilan lisible du rapprochement (aucun secret, aucun identifiant distant)."""
    prefix = "🧪 Simulation — " if report.get("dry_run") else ""
    return (
        f"{prefix}Bilan : {report['checked']} boîte(s) examinée(s), "
        f"{len(report['reconciled'])} rapprochée(s), "
        f"{len(report['ambiguous'])} à traiter manuellement."
    )


async def _run(args: argparse.Namespace) -> None:
    bulk = getattr(args, "bulk", 0)
    if bulk < 0:
        raise SystemExit("--bulk doit être positif ou nul.")

    async with httpx.AsyncClient(timeout=60) as http:
        connection = psycopg2.connect(settings.DATABASE_URL)
        connection.autocommit = False
        try:
            if args.command in {"prepare", "reset"}:
                print(f"🔌 Provisionnement (PostgreSQL : {settings.mask_dsn(settings.DATABASE_URL)})")
                await dataset.prepare(
                    connection,
                    _admin(http),
                    reset=args.command == "reset" or getattr(args, "reset", False),
                )
            if args.command == "pilot":
                print(
                    "🔌 Provisionnement du pilote "
                    f"(PostgreSQL : {settings.mask_dsn(settings.DATABASE_URL)})"
                )
                await pilot.provision(connection, _admin(http))
            if args.command == "admin":
                print(
                    "🏢 Raccordement du super-admin à l'organisation Pierre "
                    f"(PostgreSQL : {settings.mask_dsn(settings.DATABASE_URL)})"
                )
                await pilot.attach_super_admin(connection, _admin(http))
            if args.command == "mailboxes":
                print(
                    "📬 Ajout de boîtes à un hôtel existant "
                    f"(PostgreSQL : {settings.mask_dsn(settings.DATABASE_URL)})"
                )
                await mailboxes.provision(
                    connection,
                    _admin(http),
                    domain=args.domain,
                    spec=args.mailboxes,
                )
            if args.command == "reconcile":
                scope = args.domain or (f"org_id={args.org_id}" if args.org_id else "toutes")
                print(
                    f"🔗 Rapprochement des boîtes déjà en service ({scope}) "
                    f"(PostgreSQL : {settings.mask_dsn(settings.DATABASE_URL)})"
                )
                report = await mailboxes.reconcile(
                    connection,
                    _admin(http),
                    domain=args.domain,
                    org_id=args.org_id,
                    dry_run=args.dry_run,
                )
                print(_reconcile_summary(report))
            if args.command in {"corpus", "reset"}:
                print("✉️  Remplissage du corpus")
                await corpus.seed(http, bulk=bulk)
        finally:
            connection.close()


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
