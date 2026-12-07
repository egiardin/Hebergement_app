"""Jeu de données de test de la messagerie Pierre Workspace (tâche T02).

Deux organisations, trois adresses dans l'hôtel A, une adresse dans l'hôtel B, plus une
boîte de capture locale pour les envois de test. Les commandes `prepare` (idempotente) et
`reset` (repart de zéro) provisionnent PostgreSQL **et** Stalwart, avec un mot de passe de
boîte déterministe chiffré en base, puis la commande `corpus` remplit le courrier.

Exécution depuis `services/api` :

    python -m fixtures prepare
    python -m fixtures corpus
"""
