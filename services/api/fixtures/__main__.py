"""CLI des fixtures de la messagerie (tâche T02).

Depuis `services/api` :

    python -m fixtures prepare           # provisionne PG + Stalwart (idempotent)
    python -m fixtures prepare --reset   # repart de zéro avant de provisionner
    python -m fixtures corpus            # purge puis remplit le corpus de test
    python -m fixtures corpus --bulk 200 # ajoute un lot volumineux à la demande
    python -m fixtures reset             # prepare --reset puis corpus
    python -m fixtures pilot             # provisionne le pilote public (hôtel fictif)

`prepare`/`corpus`/`reset` alimentent le **jeu de démonstration local** ;
`pilot` provisionne la **pile publique** (hôtel fictif + super-admin Pierre) avec
des identifiants propres au pilote exigés (voir `fixtures.settings.pilot_env`) et
sans jamais réécrire un mot de passe existant.

Les identifiants sont lus dans l'environnement (voir `fixtures.settings`) : aucun secret
n'est codé en dur, et la chaîne de connexion PostgreSQL est **masquée** dans les traces.
"""

from __future__ import annotations

import argparse
import asyncio

import httpx
import psycopg2

from app.services.stalwart_admin import StalwartAdmin

from . import corpus, dataset, pilot, settings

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
    return parser


def _admin(http: httpx.AsyncClient) -> StalwartAdmin:
    user, password = settings.recovery_credentials()
    return StalwartAdmin(http, user, password, settings.ADMIN_SESSION_URL)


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
