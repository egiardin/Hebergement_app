"""Point d'entrée historique du seed de développement (compatibilité).

Le jeu de données a été unifié dans le paquet `fixtures` (tâche T02) : il provisionne
désormais PostgreSQL **et** les comptes Stalwart via une source de vérité unique. Ce
script ne fait que déléguer, pour ne pas laisser une seconde définition des données.

Préférer la commande :

    python -m fixtures prepare

Usage historique conservé :

    DATABASE_URL=postgresql://admin:supersecret_local@localhost:5432/hebergeur_ia python seed.py
"""

from __future__ import annotations

import sys

from fixtures.__main__ import main

if __name__ == "__main__":
    main(["prepare", *sys.argv[1:]])
