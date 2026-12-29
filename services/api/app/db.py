"""Accès données PostgreSQL (pattern Repository) pour l'API Lot 2.

Le routeur ne parle jamais directement à psycopg2 : il appelle les méthodes de
`PgRepo`. Les tests injectent un faux dépôt via `app.dependency_overrides`.
"""
import json
from datetime import date, datetime, timezone
from typing import Mapping, Optional

import psycopg2
import psycopg2.extras

from .config import DATABASE_URL

# Espace de nommage du **verrou consultatif** par boîte (`pg_advisory_lock`). Un
# identifiant distinct des autres usages éventuels, avec `mailbox_id` comme clé :
# deux processus API qui mutent la **même** boîte prennent le même verrou et se
# sérialisent ; deux boîtes différentes restent indépendantes.
MAILBOX_LOCK_NAMESPACE = 0x4D424F58  # « MBOX »


class InvitationConflict(Exception):
    """Une invitation **en attente** existe déjà pour cette (hôtel, adresse).

    Levée quand la création se heurte à l'index unique partiel
    `idx_invitations_pending_email` — y compris lors de deux demandes
    concurrentes pour la même adresse. Le routeur la traduit en **409**.
    """


class OrgConflict(Exception):
    """Un **domaine** est déjà rattaché à une autre organisation.

    Levée quand la création ou la modification se heurte à la contrainte
    `UNIQUE` de `organizations.domain` — y compris lors de deux demandes
    concurrentes pour le même domaine. Le routeur la traduit en **409**.
    """


class OrgArchived(Exception):
    """L'organisation est **archivée** : l'opération d'invitation est refusée.

    Levée par `PgRepo` quand le verrou de ligne sur `organizations`
    (`SELECT … FOR UPDATE`) révèle, **dans la même transaction** que l'écriture,
    que l'organisation vient d'être archivée — éventuellement par une
    transaction concurrente validée en premier. La transaction est alors
    annulée : aucun jeton n'est consommé, aucune invitation ni aucun compte n'est
    écrit. Les appelants la traduisent en **409**.
    """


class MailboxConflict(Exception):
    """L'**adresse** visée est déjà utilisée par une autre boîte.

    Levée par `PgRepo.reserve_mailbox` quand l'`INSERT` se heurte à la contrainte
    `UNIQUE` de `mailboxes.address` — y compris lors de deux créations
    concurrentes pour la même adresse. Le routeur la traduit en **409**.
    """


class QuotaExceeded(Exception):
    """La **place** demandée dépasse le quota de l'organisation.

    Levée dans la transaction de réservation quand l'usage atteint le quota, ou
    quand le quota n'est **pas réglé** (`quota is None` : libre-service fermé).
    Le routeur la traduit en **409** avec un motif lisible (`reason`).
    """

    def __init__(self, reason: str, quota: Optional[int], used: int):
        super().__init__(reason)
        self.reason = reason
        self.quota = quota
        self.used = used


def get_connection():
    """Ouvre une connexion PostgreSQL (utilisée en dépendance FastAPI)."""
    return psycopg2.connect(DATABASE_URL)


# Colonnes d'une boîte renvoyées par les lectures et les écritures de gestion.
# `op_token` (jeton d'opération, migration 007) sert de **compare-and-set** : une
# confirmation ne s'applique que si le jeton est encore celui de l'opération, ce
# qui neutralise un **retour tardif** (voir `services/mailboxes.py`).
_MAILBOX_VIEW = (
    "id, org_id, address, display_name, state, stalwart_account_id, "
    "credentials_encrypted, op_token, permissions_before_suspend, created_at, "
    "provisioned_at, suspended_at, "
    "last_error"
)


def _iso_utc(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_geo_score(crawls: int, live_fetches: int, human_referrals: int, errors_404: int) -> int:
    """Score GEO 0-100 (heuristique documentée).

    - 45 pts max : couverture des crawls (1 pt / crawl)
    - 30 pts max : réponses live (2 pts / live fetch)
    - 25 pts max : clics humains (5 pts / referral)
    - malus : 3 pts par erreur 404
    """
    score = min(crawls, 45) + min(live_fetches * 2, 30) + min(human_referrals * 5, 25)
    score -= errors_404 * 3
    return max(0, min(100, score))


class PgRepo:
    """Dépôt reposant sur une connexion psycopg2."""

    def __init__(self, conn):
        self.conn = conn

    # --- Helpers bas niveau ------------------------------------------------
    def _query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def _one(self, sql: str, params: tuple = ()) -> Optional[dict]:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    # --- Auth --------------------------------------------------------------
    def get_user_by_email(self, email: str) -> Optional[dict]:
        return self._one(
            """
            SELECT u.id, u.email, u.password_hash, u.full_name, u.role, u.org_id,
                   u.org_role, u.status, u.session_epoch, u.access_expires_at,
                   o.name AS org_name, o.domain AS domain, o.plan AS plan
            FROM users u
            LEFT JOIN organizations o ON o.id = u.org_id
            WHERE u.email = %s
            """,
            (email,),
        )

    def get_user_by_id(self, user_id: int) -> Optional[dict]:
        return self._one(
            """
            SELECT u.id, u.email, u.password_hash, u.full_name, u.role, u.org_id,
                   u.org_role, u.status, u.session_epoch, u.access_expires_at,
                   o.name AS org_name, o.domain AS domain, o.plan AS plan
            FROM users u
            LEFT JOIN organizations o ON o.id = u.org_id
            WHERE u.id = %s
            """,
            (user_id,),
        )

    # --- Utilisateurs & droits d'accès (Lot 8) ----------------------------
    def list_org_users(self, org_id: int) -> list[dict]:
        """Logins d'une organisation : rôle d'hôtel, état, droits et boîtes rattachées."""
        return self._query(
            """
            SELECT u.id, u.email, u.full_name, u.role,
                   u.org_role, u.status, u.access_expires_at,
                   COALESCE(array_agg(um.mailbox_id ORDER BY um.mailbox_id)
                            FILTER (WHERE um.mailbox_id IS NOT NULL),
                            ARRAY[]::int[]) AS mailbox_ids,
                   COALESCE((SELECT array_agg(up.permission ORDER BY up.permission)
                               FROM user_permissions up
                              WHERE up.user_id = u.id),
                            ARRAY[]::text[]) AS permissions
              FROM users u
              LEFT JOIN user_mailboxes um ON um.user_id = u.id
             WHERE u.org_id = %s
             GROUP BY u.id
             ORDER BY u.id
            """,
            (org_id,),
        )

    def list_org_mailboxes(self, org_id: int) -> list[dict]:
        """Boîtes d'une organisation, avec leur **état** (migration 006).

        Renvoie les colonnes **publiques** : l'attribution de droits ne se fait que
        sur des boîtes de l'organisation, tandis que l'écran de gestion affiche
        l'état (active/suspendue/suspension en cours/échec), l'échéance de
        suspension et le **motif** du dernier échec (ligne **reprenable**). Aucun
        secret (`credentials_encrypted`, `op_token`) n'est jamais exposé.
        """
        return self._query(
            """
            SELECT id, org_id, address, display_name, state,
                   created_at, provisioned_at, suspended_at, last_error
              FROM mailboxes
             WHERE org_id = %s
             ORDER BY is_default DESC, id
            """,
            (org_id,),
        )

    def create_user(
        self, org_id: int, email: str, password_hash: str, full_name: str, role: str
    ) -> Optional[dict]:
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                INSERT INTO users (org_id, email, password_hash, full_name, role)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, email, full_name, role
                """,
                (org_id, email, password_hash, full_name, role),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def set_user_mailboxes(self, user_id: int, mailbox_ids: list[int]) -> None:
        """Remplace les rattachements d'un login (liste vide = propriétaire)."""
        with self.conn, self.conn.cursor() as cur:
            cur.execute("DELETE FROM user_mailboxes WHERE user_id = %s", (user_id,))
            if mailbox_ids:
                cur.executemany(
                    "INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (%s, %s)",
                    [(user_id, mailbox_id) for mailbox_id in mailbox_ids],
                )

    # --- Organisations / Admin --------------------------------------------
    def get_org(self, org_id: int) -> Optional[dict]:
        return self._one(
            "SELECT id, name, domain, plan, status, archived_at, mailbox_quota "
            "FROM organizations WHERE id = %s",
            (org_id,),
        )

    @staticmethod
    def _lock_org_for_write(cur, org_id: int) -> str:
        """Verrouille la ligne d'organisation et refuse si elle est archivée.

        À appeler **dans la même transaction** que l'écriture d'invitation
        (création, rotation, consommation). Le `SELECT … FOR UPDATE` sérialise
        l'opération avec l'archivage (`set_org_status`, qui verrouille la même
        ligne) : si l'archivage est validé en premier, cette transaction attend
        son commit, constate l'état `archived` et lève `OrgArchived` — l'appelant
        annule alors l'opération sans consommer le lien ni créer de compte. Levée
        `KeyError` si l'organisation n'existe pas.
        """
        cur.execute(
            "SELECT status FROM organizations WHERE id = %s FOR UPDATE", (org_id,)
        )
        row = cur.fetchone()
        if row is None:
            raise KeyError(org_id)
        status = (row["status"] if isinstance(row, dict) else row[0]) or "active"
        if status == "archived":
            raise OrgArchived(org_id)
        return status

    def org_domain_dependencies(self, org_id: int, domain: str) -> dict:
        """Compte les dépendances d'une organisation à son **domaine**.

        Sert au verrouillage du domaine : tant qu'un site, des boîtes ou des
        mesures historiques (événements de site ou hits GEO) sont rattachés au
        domaine, le changer orphelinerait ces données. Renvoie
        ``{"sites", "mailboxes", "measurements"}`` (entiers ≥ 0).
        """
        row = self._one(
            """
            SELECT
              (SELECT COUNT(*) FROM sites WHERE org_id = %s)       AS sites,
              (SELECT COUNT(*) FROM mailboxes WHERE org_id = %s)   AS mailboxes,
              (SELECT COUNT(*) FROM site_events WHERE domain = %s) AS site_events,
              (SELECT COUNT(*) FROM bot_hits WHERE domain = %s)    AS bot_hits
            """,
            (org_id, org_id, domain, domain),
        ) or {}
        return {
            "sites": int(row.get("sites") or 0),
            "mailboxes": int(row.get("mailboxes") or 0),
            "measurements": int(row.get("site_events") or 0)
            + int(row.get("bot_hits") or 0),
        }

    def list_orgs_with_stats(self, days: int = 7) -> list[dict]:
        return self._query(
            """
            SELECT o.id, o.name, o.domain, o.plan, o.status, o.archived_at,
                   o.mailbox_quota,
                   (SELECT COUNT(*) FROM mailboxes m WHERE m.org_id = o.id) AS mailbox_count,
                   (SELECT COUNT(*) FROM bot_hits b
                     WHERE b.domain = o.domain
                       AND b.ts >= NOW() - make_interval(days => %s)) AS hits_7d
            FROM organizations o
            ORDER BY o.id
            """,
            (days,),
        )

    def create_org(
        self,
        name: str,
        domain: str,
        plan: str,
        actor_user_id: Optional[int] = None,
    ) -> dict:
        """Crée une organisation (état `active`) **et** journalise l'acte.

        Aucun compte ni rattachement de boîte n'est créé ici : **le créateur
        d'une organisation ne reçoit aucun rattachement automatique** (l'accès se
        donne ensuite, explicitement, par invitation ou par désignation).
        Un domaine déjà pris lève `OrgConflict` (contrainte `UNIQUE`).
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            try:
                cur.execute(
                    """
                    INSERT INTO organizations (name, domain, plan, status)
                    VALUES (%s, %s, %s, 'active')
                    RETURNING id, name, domain, plan, status, archived_at
                    """,
                    (name, domain, plan),
                )
            except psycopg2.errors.UniqueViolation as exc:
                raise OrgConflict(domain) from exc
            org = dict(cur.fetchone())
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, 'organization_created', %s::jsonb)
                """,
                (org["id"], actor_user_id, json.dumps({"domain": domain, "plan": plan})),
            )
            return org

    def update_org(
        self,
        org_id: int,
        name: str,
        domain: str,
        plan: str,
        actor_user_id: Optional[int] = None,
    ) -> dict:
        """Met à jour l'identité d'une organisation et journalise l'acte.

        Un domaine déjà pris par une **autre** organisation lève `OrgConflict`.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            try:
                cur.execute(
                    """
                    UPDATE organizations SET name = %s, domain = %s, plan = %s
                     WHERE id = %s
                    RETURNING id, name, domain, plan, status, archived_at
                    """,
                    (name, domain, plan, org_id),
                )
            except psycopg2.errors.UniqueViolation as exc:
                raise OrgConflict(domain) from exc
            row = cur.fetchone()
            if row is None:
                raise KeyError(org_id)
            org = dict(row)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, 'organization_updated', %s::jsonb)
                """,
                (org_id, actor_user_id, json.dumps({"domain": domain, "plan": plan})),
            )
            return org

    def set_org_status(
        self, org_id: int, status: str, actor_user_id: Optional[int] = None
    ) -> dict:
        """Archive (`archived`) ou réactive (`active`) une organisation.

        Opération **réversible** : rien n'est supprimé (comptes, boîtes, droits
        et historiques conservés). L'archivage date l'organisation, la
        réactivation efface cette date.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            # Verrou de ligne **avant** l'écriture : l'archivage et la
            # réactivation se sérialisent avec les écritures d'invitation
            # (`create_invitation`, `rotate_invitation_token`,
            # `accept_invitation`), qui prennent le même verrou. On ne refuse
            # **pas** l'état `archived` ici : réactiver doit rester possible.
            cur.execute("SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org_id,))
            cur.execute(
                """
                UPDATE organizations
                   SET status = %s,
                       archived_at = CASE WHEN %s = 'archived' THEN NOW() ELSE NULL END
                 WHERE id = %s
                RETURNING id, name, domain, plan, status, archived_at
                """,
                (status, status, org_id),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(org_id)
            org = dict(row)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, %s, '{}'::jsonb)
                """,
                (
                    org_id,
                    actor_user_id,
                    "organization_archived" if status == "archived" else "organization_reactivated",
                ),
            )
            return org

    # --- Boîtes mail : gestion (migration 006) ---------------------------
    # L'**usage** d'une organisation est le nombre de ses lignes `mailboxes`,
    # tous états confondus : une boîte suspendue **occupe** une place, une
    # création en cours en **réserve** une, une suppression (destruction de la
    # ligne) en **libère** une.
    def count_org_mailboxes(self, org_id: int) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM mailboxes WHERE org_id = %s", (org_id,))
        return int((row or {}).get("n") or 0)

    def get_mailbox(self, mailbox_id: int) -> Optional[dict]:
        return self._one(
            f"SELECT {_MAILBOX_VIEW} FROM mailboxes WHERE id = %s",
            (mailbox_id,),
        )

    def get_mailbox_by_address(self, address: str) -> Optional[dict]:
        """Boîte portant une adresse (unicité globale), tous états confondus."""
        return self._one(
            f"SELECT {_MAILBOX_VIEW} FROM mailboxes WHERE address = %s",
            (address,),
        )

    def list_mailboxes_missing_account(self, org_id: Optional[int] = None) -> list[dict]:
        """Boîtes **sans preuve de rattachement** (`stalwart_account_id` vide).

        Cible de la **procédure de rapprochement** des boîtes déjà en service avant
        l'introduction de la colonne (migration 007). Le filtre est **idempotent** :
        une boîte rapprochée (identifiant enregistré) n'apparaît plus.
        """
        if org_id is None:
            return self._query(
                f"SELECT {_MAILBOX_VIEW} FROM mailboxes "
                "WHERE stalwart_account_id IS NULL ORDER BY id"
            )
        return self._query(
            f"SELECT {_MAILBOX_VIEW} FROM mailboxes "
            "WHERE stalwart_account_id IS NULL AND org_id = %s ORDER BY id",
            (org_id,),
        )

    def set_mailbox_account_id(self, mailbox_id: int, stalwart_account_id: str) -> Optional[dict]:
        """Enregistre la **preuve de rattachement** d'une boîte, **sans** rien d'autre.

        N'écrit que `stalwart_account_id` **et seulement s'il manque**
        (`WHERE … IS NULL`) : ni le secret, ni l'état, ni les messages, ni les
        rattachements. **Rejouable** : un rapprochement déjà appliqué renvoie `None`
        sans effet.
        """
        return self._write_mailbox(
            f"UPDATE mailboxes SET stalwart_account_id = %s "
            f"WHERE id = %s AND stalwart_account_id IS NULL RETURNING {_MAILBOX_VIEW}",
            (stalwart_account_id, mailbox_id),
        )

    def reserve_mailbox(
        self,
        org_id: int,
        address: str,
        display_name: str,
        *,
        capacity: str,
        op_token: str,
        credentials_encrypted: str,
        actor_user_id: Optional[int] = None,
    ) -> int:
        """Réserve **atomiquement** une place et crée la ligne `provisioning`.

        Le verrou `SELECT … FOR UPDATE` sur l'organisation sérialise les
        réservations concurrentes : pour la **dernière** place, deux créations
        simultanées donnent **une seule** réussite (la seconde, une fois le
        verrou obtenu, relit l'usage et constate le quota atteint → 409).

        ``capacity`` vaut ``"platform"`` (admin Pierre : **jamais** borné) ou
        ``"hotel"`` (borné au quota ; `quota is None` ⇒ libre-service **fermé**).
        Un domaine déjà pris lève `MailboxConflict` (contrainte `UNIQUE`), une
        organisation archivée lève `OrgArchived`, un dépassement lève
        `QuotaExceeded` — la transaction est alors annulée : aucune ligne créée.

        ``op_token`` identifie l'**opération en cours** (compare-and-set) et
        ``credentials_encrypted`` porte l'identifiant **prévu** pour cette
        opération : la reprise réutilise la même réservation et le **même** secret,
        si bien que le mot de passe enregistré dans Pierre correspond **toujours**
        à celui posé dans Stalwart.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                "SELECT status, mailbox_quota FROM organizations WHERE id = %s FOR UPDATE",
                (org_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(org_id)
            status = (row["status"] if isinstance(row, Mapping) else row[0]) or "active"
            if status == "archived":
                raise OrgArchived(org_id)
            quota = row["mailbox_quota"] if isinstance(row, Mapping) else row[1]
            cur.execute("SELECT id FROM mailboxes WHERE address = %s", (address,))
            if cur.fetchone() is not None:
                raise MailboxConflict(address)
            cur.execute("SELECT COUNT(*) AS n FROM mailboxes WHERE org_id = %s", (org_id,))
            used = int(cur.fetchone()["n"])
            if capacity != "platform":
                if quota is None:
                    raise QuotaExceeded("self_service_closed", quota, used)
                if used >= int(quota):
                    raise QuotaExceeded("quota_reached", quota, used)
            cur.execute(
                """
                INSERT INTO mailboxes
                    (org_id, address, display_name, stalwart_principal,
                     credentials_encrypted, state, op_token)
                VALUES (%s, %s, %s, %s, %s, 'provisioning', %s)
                RETURNING id
                """,
                (org_id, address, display_name, address, credentials_encrypted, op_token),
            )
            mailbox_id = int(cur.fetchone()["id"])
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, 'mailbox_reserved', %s::jsonb)
                """,
                (org_id, actor_user_id, json.dumps({"address": address})),
            )
            return mailbox_id

    def try_mailbox_guard(self, mailbox_id: int) -> bool:
        """**Tente** d'acquérir le verrou par boîte **sans attendre**.

        Utilise `pg_try_advisory_lock` (espace de nommage
        `MAILBOX_LOCK_NAMESPACE`, clé = `mailbox_id`) : renvoie `True` si le verrou
        est pris, `False` **immédiatement** s'il est déjà détenu par une autre
        session. L'appelant (une route **async**) choisit alors d'**attendre en
        rendant la main** à la boucle d'événements, au lieu de la figer : un
        `pg_advisory_lock` bloquant interbloquerait un worker API
        **mono-processus** (deux requêtes sur la même boucle d'événements).

        Le verrou est **de session** : il sérialise aussi les mutations venues de
        **processus API distincts** (la clé vit dans PostgreSQL) et est relâché par
        `release_mailbox_guard`, ou de toute façon à la fermeture de la connexion
        (fin de requête, y compris en cas d'arrêt brutal du processus). Il ne
        remplace **pas** le compare-and-set du jeton d'opération : le verrou
        empêche deux mutations **simultanées** d'atteindre Stalwart, le jeton
        neutralisant en plus un **retour tardif**.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock(%s, %s)",
                (MAILBOX_LOCK_NAMESPACE, int(mailbox_id)),
            )
            row = cur.fetchone()
        return bool(row[0]) if row else False

    def release_mailbox_guard(self, mailbox_id: int) -> None:
        """Relâche le verrou par boîte (sans effet s'il n'est pas détenu)."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_unlock(%s, %s)",
                    (MAILBOX_LOCK_NAMESPACE, int(mailbox_id)),
                )
        except Exception:
            # Connexion déjà invalidée : le verrou tombera avec la session.
            pass

    def claim_mailbox_operation(
        self,
        mailbox_id: int,
        *,
        op_token: str,
        expected_token: Optional[str] = None,
        credentials_encrypted: Optional[str] = None,
    ) -> Optional[dict]:
        """Pose un **jeton d'opération neuf** : compare-and-set **strict**.

        Appelée au début d'une opération sur une boîte **existante** (reprise,
        suspension, réactivation, suppression). Quand ``expected_token`` est fourni,
        le jeton courant doit **encore** valoir cette valeur : l'`UPDATE` conditionné
        garantit qu'**un seul** des deux appels concurrents réussit (le second ne
        trouve plus le jeton attendu → renvoie `None`), si bien qu'**une seule**
        opération atteint Stalwart. Le nouveau jeton remplace l'ancien : un **retour
        tardif** d'une opération plus ancienne ne peut plus écraser le nouvel état.

        Renvoie la ligne à jour, ou `None` si la boîte a disparu **ou** si un autre
        acteur a pris la main entre la lecture et la pose du jeton.
        """
        conditions = "id = %s"
        params: list[Any] = [op_token]
        if credentials_encrypted is None:
            sql = "UPDATE mailboxes SET op_token = %s"
        else:
            sql = "UPDATE mailboxes SET op_token = %s, credentials_encrypted = %s"
            params.append(credentials_encrypted)
        sql += f" WHERE {conditions}"
        params.append(mailbox_id)
        if expected_token is not None:
            sql += " AND op_token = %s"
            params.append(expected_token)
        sql += f" RETURNING {_MAILBOX_VIEW}"
        return self._write_mailbox(sql, tuple(params))

    def set_mailbox_provisioned(
        self,
        mailbox_id: int,
        *,
        credentials_encrypted: str,
        op_token: str,
        stalwart_account_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Confirme une boîte réservée : `active` + identifiants chiffrés.

        Idempotent vis-à-vis d'une relance (`provisioning` **ou** `failed`) et
        **conditionné au jeton d'opération** : un **retour tardif** (jeton
        remplacé par une opération plus récente) ne s'applique pas et renvoie
        `None`. `stalwart_account_id` fixe la **preuve de propriété** ultérieure
        (il devra correspondre au compte distant avant toute modification).
        """
        return self._write_mailbox(
            f"""
            UPDATE mailboxes
               SET state = 'active',
                   credentials_encrypted = %s,
                   stalwart_account_id = COALESCE(%s, stalwart_account_id),
                   provisioned_at = NOW(),
                   suspended_at = NULL,
                   last_error = NULL
             WHERE id = %s AND op_token = %s AND state IN ('provisioning', 'failed')
            RETURNING {_MAILBOX_VIEW}
            """,
            (credentials_encrypted, stalwart_account_id, mailbox_id, op_token),
        )

    def set_mailbox_state(
        self,
        mailbox_id: int,
        state: str,
        *,
        op_token: str,
        last_error: Optional[str] = None,
    ) -> Optional[dict]:
        """Change l'**état** d'une boîte (suspension, échec, réactivation).

        `suspended_at` est daté à la suspension **confirmée** et effacé à la
        réactivation ; un état **intermédiaire** (`suspending`) ne le modifie pas.
        **Conditionné au jeton d'opération** : un retour tardif ne s'applique pas
        (renvoie `None`). Aucune donnée (messages, brouillons, rattachements) n'est
        touchée : seule la colonne d'état change.
        """
        return self._write_mailbox(
            f"""
            UPDATE mailboxes
               SET state = %s,
                   suspended_at = CASE
                       WHEN %s = 'suspended' THEN COALESCE(suspended_at, NOW())
                       WHEN %s = 'active' THEN NULL
                       ELSE suspended_at END,
                   last_error = %s
             WHERE id = %s AND op_token = %s
            RETURNING {_MAILBOX_VIEW}
            """,
            (state, state, state, last_error, mailbox_id, op_token),
        )

    def set_mailbox_permission_reference(
        self, mailbox_id: int, reference: Optional[str], *, op_token: str
    ) -> Optional[dict]:
        """Écrit (ou **efface**) l'**état de référence** des permissions d'une boîte.

        ``reference`` est le bloc `permissions` sérialisé **lu avant** la première
        écriture distante de la suspension ; ``None`` l'**efface** (à la
        réactivation, pour que la suspension suivante reparte d'un état neuf).

        La valeur écrite est appliquée **au moment de l'appel** (pas de
        `COALESCE`) : l'appelant ne rappelle cette méthode **que** lorsqu'il n'a pas
        déjà de référence (suspension) — une **relance** repasse donc la référence
        **déjà conservée** à Stalwart et **n'écrase pas** ici. **Conditionné au
        jeton d'opération** (un retour tardif ne s'applique pas).
        """
        return self._write_mailbox(
            f"""
            UPDATE mailboxes
               SET permissions_before_suspend = %s
             WHERE id = %s AND op_token = %s
            RETURNING {_MAILBOX_VIEW}
            """,
            (reference, mailbox_id, op_token),
        )

    def set_mailbox_credentials(
        self,
        mailbox_id: int,
        *,
        credentials_encrypted: str,
        op_token: str,
        stalwart_account_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Réécrit les identifiants chiffrés (réactivation : mot de passe neuf).

        ``stalwart_account_id`` met à jour la **preuve de propriété** si le compte
        distant a dû être recréé (`COALESCE` : `None` ne l'efface pas).
        **Conditionné au jeton d'opération** (retour tardif neutralisé).
        """
        return self._write_mailbox(
            f"""
            UPDATE mailboxes
               SET credentials_encrypted = %s,
                   stalwart_account_id = COALESCE(%s, stalwart_account_id)
             WHERE id = %s AND op_token = %s
            RETURNING {_MAILBOX_VIEW}
            """,
            (credentials_encrypted, stalwart_account_id, mailbox_id, op_token),
        )

    def finalize_mailbox_reactivation(
        self,
        mailbox_id: int,
        *,
        credentials_encrypted: str,
        op_token: str,
        stalwart_account_id: Optional[str] = None,
    ) -> Optional[dict]:
        """**Finalise** une réactivation : `active` + référence effacée, **une** transaction.

        Groupe dans **une seule** transaction PostgreSQL les écritures de fin de
        réactivation : identifiants chiffrés, preuve de propriété
        (`stalwart_account_id`, en `COALESCE` : `None` ne l'écrase pas), **effacement
        de la référence** (`permissions_before_suspend = NULL`) et passage à
        `active` (`suspended_at = NULL`). Une interruption de l'API entre
        l'effacement de la référence et le passage à `active` ne peut donc plus
        laisser une boîte **mi-finalisée** : soit la transaction s'applique
        entièrement, soit **rien** — l'état reste **reprenable** et la **référence**
        reste **intacte**.

        **Conditionnée au jeton d'opération** : un **retour tardif** (une autre
        opération a pris la main) n'a aucun effet et renvoie `None`.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                f"""
                UPDATE mailboxes
                   SET state = 'active',
                       credentials_encrypted = %s,
                       stalwart_account_id = COALESCE(%s, stalwart_account_id),
                       permissions_before_suspend = NULL,
                       suspended_at = NULL,
                       last_error = NULL
                 WHERE id = %s AND op_token = %s
                RETURNING {_MAILBOX_VIEW}
                """,
                (credentials_encrypted, stalwart_account_id, mailbox_id, op_token),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def delete_mailbox(
        self,
        mailbox_id: int,
        *,
        op_token: str,
        actor_user_id: Optional[int] = None,
    ) -> Optional[dict]:
        """**Supprime** la boîte (destruction) et **nettoie ses rattachements**.

        La place est libérée au retour de cette transaction. Les rattachements
        (`user_mailboxes`) sont retirés dans la **même** transaction que la ligne
        pour ne laisser aucune référence orpheline. **Conditionnée au jeton
        d'opération** : si une opération plus récente a pris la main, la
        destruction n'a pas lieu (renvoie `None`).
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                "DELETE FROM mailboxes WHERE id = %s AND op_token = %s "
                "RETURNING id, org_id, address, display_name",
                (mailbox_id, op_token),
            )
            row = cur.fetchone()
            if row is None:
                return None
            removed = dict(row)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, 'mailbox_deleted', %s::jsonb)
                """,
                (removed["org_id"], actor_user_id, json.dumps({"address": removed["address"]})),
            )
            return removed

    def set_org_mailbox_quota(
        self, org_id: int, quota: Optional[int], *, actor_user_id: Optional[int] = None
    ) -> dict:
        """Règle le **nombre maximal de boîtes** d'une organisation (Pierre seul).

        Journalise l'acte (`mailbox_quota_updated`). Abaisser le quota **sous**
        l'usage courant ne touche pas les boîtes existantes : seules les
        nouvelles créations en libre-service sont bloquées.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                "SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org_id,)
            )
            if cur.fetchone() is None:
                raise KeyError(org_id)
            cur.execute(
                "UPDATE organizations SET mailbox_quota = %s WHERE id = %s "
                "RETURNING id, name, domain, plan, status, archived_at, mailbox_quota",
                (quota, org_id),
            )
            org = dict(cur.fetchone())
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, details)
                VALUES (%s, %s, 'mailbox_quota_updated', %s::jsonb)
                """,
                (org_id, actor_user_id, json.dumps({"quota": quota})),
            )
            return org

    def _write_mailbox(self, sql: str, params: tuple) -> Optional[dict]:
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    # --- Analytics GEO -----------------------------------------------------
    def analytics_summary(self, domain: str, days: int) -> dict:
        kpi_row = self._one(
            """
            SELECT
              COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
              COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
              COUNT(*) FILTER (WHERE hit_type = 'referral') AS human_referrals,
              COUNT(*) FILTER (WHERE bot_category = 'blocked') AS blocked_scrapers,
              COUNT(*) FILTER (WHERE status = 404)          AS errors_404,
              COALESCE(AVG(latency_ms), 0)                  AS avg_latency_ms,
              COALESCE(SUM(bytes_sent), 0)                  AS bytes_ai
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
            """,
            (domain, days),
        ) or {}

        crawls = int(kpi_row.get("crawls") or 0)
        live = int(kpi_row.get("live_fetches") or 0)
        refs = int(kpi_row.get("human_referrals") or 0)
        errors = int(kpi_row.get("errors_404") or 0)

        kpi = {
            "geo_score": compute_geo_score(crawls, live, refs, errors),
            "ai_visits": crawls + live + refs,
            "crawls": crawls,
            "live_fetches": live,
            "human_referrals": refs,
            "blocked_scrapers": int(kpi_row.get("blocked_scrapers") or 0),
            "errors_404": errors,
            "avg_latency_ms": round(float(kpi_row.get("avg_latency_ms") or 0), 2),
            "bytes_ai": int(kpi_row.get("bytes_ai") or 0),
        }

        by_bot = [
            {"bot_name": r["bot_name"], "hits": int(r["hits"])}
            for r in self._query(
                """
                SELECT bot_name, COUNT(*) AS hits
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY bot_name ORDER BY hits DESC
                """,
                (domain, days),
            )
        ]

        timeline = [
            {
                "day": r["day"],
                "crawls": int(r["crawls"]),
                "live_fetches": int(r["live_fetches"]),
                "referrals": int(r["referrals"]),
            }
            for r in self._query(
                """
                SELECT to_char(date_trunc('day', ts), 'YYYY-MM-DD') AS day,
                       COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
                       COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
                       COUNT(*) FILTER (WHERE hit_type = 'referral') AS referrals
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY 1 ORDER BY 1
                """,
                (domain, days),
            )
        ]

        top_pages = [
            {
                "domain": r["domain"],
                "path": r["path"],
                "hits": int(r["hits"]),
                "live_hits": int(r["live_hits"]),
                "human_clicks": int(r["human_clicks"]),
            }
            for r in self._query(
                """
                SELECT domain, path, COUNT(*) AS hits,
                       COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_hits,
                       COUNT(*) FILTER (WHERE hit_type = 'referral') AS human_clicks
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                GROUP BY domain, path ORDER BY hits DESC LIMIT 10
                """,
                (domain, days),
            )
        ]

        alerts_404 = [
            {
                "domain": r["domain"],
                "path": r["path"],
                "bot_name": r["bot_name"],
                "hits": int(r["hits"]),
            }
            for r in self._query(
                """
                SELECT domain, path, bot_name, COUNT(*) AS hits
                FROM bot_hits
                WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
                  AND status = 404
                GROUP BY domain, path, bot_name ORDER BY hits DESC LIMIT 20
                """,
                (domain, days),
            )
        ]

        geo_files = {"/llms.txt": 0, "/robots.txt": 0, "/sitemap.xml": 0}
        for r in self._query(
            """
            SELECT path, COUNT(*) AS hits
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
              AND path IN ('/llms.txt', '/robots.txt', '/sitemap.xml')
            GROUP BY path
            """,
            (domain, days),
        ):
            geo_files[r["path"]] = int(r["hits"])

        return {
            "domain": domain,
            "days": days,
            "kpi": kpi,
            "by_bot": by_bot,
            "timeline": timeline,
            "top_pages": top_pages,
            "alerts_404": alerts_404,
            "geo_files": geo_files,
        }

    def analytics_daily_rows(self, domain: str, days: int) -> list[dict]:
        return self._query(
            """
            SELECT to_char(date_trunc('day', ts), 'YYYY-MM-DD') AS day,
                   COUNT(*) FILTER (WHERE hit_type = 'crawl')    AS crawls,
                   COUNT(*) FILTER (WHERE hit_type = 'fetch')    AS live_fetches,
                   COUNT(*) FILTER (WHERE hit_type = 'referral') AS referrals,
                   COUNT(*) FILTER (WHERE status = 404)          AS errors_404
            FROM bot_hits
            WHERE domain = %s AND ts >= NOW() - make_interval(days => %s)
            GROUP BY 1 ORDER BY 1
            """,
            (domain, days),
        )

    # --- Dashboard hôtelier V1 --------------------------------------------
    def get_org_by_domain(self, domain: str) -> Optional[dict]:
        return self._one(
            "SELECT id, name, domain, plan FROM organizations WHERE domain = %s",
            (domain,),
        )

    def get_site_by_key(self, site_key: str) -> Optional[dict]:
        """Résout la clé publique de collecte d'un site vers son organisation."""
        return self._one(
            "SELECT id, org_id, domain FROM sites WHERE site_key = %s",
            (site_key,),
        )

    def insert_site_events(self, rows: list[tuple]) -> int:
        """Insère un lot d'événements ; les réémissions (même `event_key`) sont ignorées."""
        if not rows:
            return 0
        with self.conn, self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO site_events
                    (domain, session_id, event_type, action, path, referer,
                     utm_source, utm_medium, utm_campaign, event_key, occurred_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (domain, event_key) DO NOTHING
                """,
                rows,
            )
            return cur.rowcount or 0

    def site_events_first_ts(self, domain: str) -> Optional[datetime]:
        """Instant du premier événement jamais reçu pour ce domaine (couverture)."""
        row = self._one(
            "SELECT MIN(occurred_at) AS first_at FROM site_events WHERE domain = %s",
            (domain,),
        )
        return row["first_at"] if row else None

    def count_site_events_since(self, domain: str, since: datetime) -> int:
        """Événements reçus depuis `since` (borne de débit, horodatage serveur)."""
        row = self._one(
            """
            SELECT COUNT(*) AS n FROM site_events
            WHERE domain = %s AND received_at >= %s
            """,
            (domain, since),
        )
        return int((row or {}).get("n") or 0)

    def list_site_events(self, domain: str, start, end) -> list[dict]:
        """Événements d'une fenêtre [start, end[ — lus par le moteur de métriques."""
        return self._query(
            """
            SELECT id, session_id, event_type, action, path, referer,
                   utm_source, utm_medium, utm_campaign, occurred_at AS ts
            FROM site_events
            WHERE domain = %s AND occurred_at >= %s AND occurred_at < %s
            ORDER BY occurred_at, id
            """,
            (domain, start, end),
        )

    def list_bot_content_rows(self, domain: str, start, end) -> list[dict]:
        """Contenus demandés par les services IA sur la fenêtre (carte D)."""
        return self._query(
            """
            SELECT bot_name, bot_category, path,
                   COUNT(*) AS requests,
                   COUNT(*) FILTER (WHERE status < 400) AS ok
            FROM bot_hits
            WHERE domain = %s AND ts >= %s AND ts < %s
            GROUP BY bot_name, bot_category, path
            ORDER BY requests DESC
            """,
            (domain, start, end),
        )

    # --- Comptes, rôles et invitations d'hôtel ----------------------------
    # (lot « Comptes et permissions hôtel »). Les opérations qui touchent à la
    # fois le compte, ses droits et ses boîtes sont **transactionnelles** : elles
    # réussissent ensemble ou sont annulées ensemble.

    def list_user_permissions(self, user_id: int) -> list[str]:
        return [
            row["permission"]
            for row in self._query(
                "SELECT permission FROM user_permissions WHERE user_id = %s ORDER BY permission",
                (user_id,),
            )
        ]

    @staticmethod
    def _write_access(cur, user_id: int, permissions, mailbox_ids, actor_user_id) -> None:
        """Écrit droits et boîtes d'un login (**mêmes curseur et transaction**)."""
        cur.execute("DELETE FROM user_permissions WHERE user_id = %s", (user_id,))
        if permissions:
            cur.executemany(
                """
                INSERT INTO user_permissions (user_id, permission, granted_by)
                VALUES (%s, %s, %s)
                """,
                [(user_id, permission, actor_user_id) for permission in permissions],
            )
        cur.execute("DELETE FROM user_mailboxes WHERE user_id = %s", (user_id,))
        if mailbox_ids:
            cur.executemany(
                "INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (%s, %s)",
                [(user_id, mailbox_id) for mailbox_id in mailbox_ids],
            )

    def create_user_with_access(
        self,
        org_id: int,
        email: str,
        password_hash: str,
        full_name: str,
        role: str,
        permissions: list[str],
        mailbox_ids: list[int],
        org_role: str = "member",
        actor_user_id: Optional[int] = None,
    ) -> dict:
        """Crée (ou active) un compte **et** ses droits dans une seule transaction.

        L'ancien code écrivait le compte puis les boîtes en deux transactions : un
        échec au second écrit laissait un compte actif sans droit. Ici, toute
        erreur annule l'ensemble.

        Le marqueur `access_migrated_at` est **posé à la création** : un compte né
        après la bascule porte déjà ses droits explicites et ne doit **jamais**
        être repris par le backfill d'un rejeu de la migration 003 (sinon il
        hériterait des droits historiques et de toutes les boîtes de son hôtel).
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                INSERT INTO users
                    (org_id, email, password_hash, full_name, role, org_role, access_migrated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
                RETURNING id, email, full_name, role, org_role, status
                """,
                (org_id, email, password_hash, full_name, role, org_role),
            )
            row = cur.fetchone()
            created = dict(row)
            self._write_access(cur, created["id"], permissions, mailbox_ids, actor_user_id)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, %s, 'account_created', %s, %s::jsonb)
                """,
                (org_id, actor_user_id, created["id"], "{}"),
            )
            created["permissions"] = list(permissions)
            created["mailbox_ids"] = list(mailbox_ids)
            return created

    def set_user_access(
        self,
        user_id: int,
        permissions: list[str],
        mailbox_ids: list[int],
        actor_user_id: Optional[int] = None,
        action: str = "access_updated",
    ) -> dict:
        """Remplace droits et boîtes d'un login, en une seule transaction."""
        with self.conn, self.conn.cursor() as cur:
            cur.execute("SELECT org_id FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
            if row is None:
                raise KeyError(user_id)
            org_id = row[0]
            self._write_access(cur, user_id, permissions, mailbox_ids, actor_user_id)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, %s, %s, %s, '{}'::jsonb)
                """,
                (org_id, actor_user_id, action, user_id),
            )
        return {"id": user_id, "permissions": list(permissions), "mailbox_ids": list(mailbox_ids)}

    def set_user_status(self, user_id: int, status: str, actor_user_id: Optional[int] = None) -> dict:
        """Active/désactive un compte. Une désactivation **révoque ses sessions**
        (incrément de `session_epoch`) tout en conservant le compte, ses boîtes et
        ses historiques."""
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                UPDATE users
                   SET status = %s,
                       session_epoch = session_epoch + CASE WHEN %s = 'disabled' THEN 1 ELSE 0 END
                 WHERE id = %s
                RETURNING id, email, org_id, status, org_role, session_epoch
                """,
                (status, status, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(user_id)
            result = dict(row)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (
                    result["org_id"],
                    actor_user_id,
                    "account_disabled" if status == "disabled" else "account_enabled",
                    user_id,
                    "{}",
                ),
            )
            return result

    def bump_session_epoch(self, user_id: int) -> int:
        """Révoque les sessions ouvertes d'un compte en cours de validité."""
        row = self._one(
            """
            UPDATE users SET session_epoch = session_epoch + 1
             WHERE id = %s
            RETURNING session_epoch
            """,
            (user_id,),
        )
        return int((row or {}).get("session_epoch") or 1)

    def set_org_role(self, user_id: int, org_role: str, actor_user_id: Optional[int] = None) -> dict:
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                UPDATE users SET org_role = %s
                 WHERE id = %s
                RETURNING id, email, org_id, org_role, status
                """,
                (org_role, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(user_id)
            result = dict(row)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (
                    result["org_id"],
                    actor_user_id,
                    "hotel_admin_granted" if org_role == "admin" else "hotel_admin_revoked",
                    user_id,
                    "{}",
                ),
            )
            return result

    def count_org_admins(self, org_id: int) -> int:
        row = self._one(
            """
            SELECT COUNT(*) AS n FROM users
             WHERE org_id = %s AND role = 'client' AND org_role = 'admin' AND status = 'active'
            """,
            (org_id,),
        )
        return int((row or {}).get("n") or 0)

    def log_access_event(
        self,
        org_id: Optional[int],
        actor_user_id: Optional[int],
        action: str,
        target_user_id: Optional[int] = None,
        details: Optional[dict] = None,
    ) -> None:
        """Journalise une modification d'accès (qui, quoi, pour quel hôtel, quand).
        Aucun jeton ni secret n'y est écrit."""
        payload = json.dumps(details or {})
        with self.conn, self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (org_id, actor_user_id, action, target_user_id, payload),
            )

    def list_access_events(self, org_id: int, limit: int = 50) -> list[dict]:
        return self._query(
            """
            SELECT e.id, e.action, e.target_user_id, e.actor_user_id,
                   a.email AS actor_email, t.email AS target_email, e.created_at
              FROM access_audit e
              LEFT JOIN users a ON a.id = e.actor_user_id
              LEFT JOIN users t ON t.id = e.target_user_id
             WHERE e.org_id = %s
             ORDER BY e.id DESC
             LIMIT %s
            """,
            (org_id, limit),
        )

    # --- Invitations -------------------------------------------------------
    def create_invitation(
        self,
        org_id: int,
        email: str,
        token_hash: str,
        permissions: list[str],
        mailbox_ids: list[int],
        expires_at: datetime,
        invited_by: Optional[int] = None,
        full_name: str = "",
        org_role: str = "member",
        kind: str = "external",
        login: Optional[str] = None,
        delivery_email: Optional[str] = None,
        duration_days: int = 0,
        duration_months: int = 0,
        mailbox_local_part: Optional[str] = None,
        created_mailbox_id: Optional[int] = None,
    ) -> dict:
        """Crée une invitation **en attente** pour (hôtel, adresse).

        `org_role` porte le rôle d'hôtel visé : `member` (défaut) ou `admin`
        (inviter l'administrateur de l'organisation). L'activation crée le compte
        avec ce rôle ; un admin d'hôtel ne reçoit aucune permission stockée.

        `email` est le **login du compte** ; `delivery_email` est l'adresse qui
        **reçoit** l'e-mail (adresse personnelle d'un salarié ; `NULL` = la
        destination est le login lui-même). `kind` distingue `staff`/`external`.
        `duration_days`/`duration_months` portent la durée d'accès d'un externe
        (elle **commence à l'activation**). `mailbox_local_part`/`created_mailbox_id`
        tracent la boîte créée pour un salarié.

        L'index unique partiel `idx_invitations_pending_email` ne tient pas
        compte de l'échéance : une invitation **expirée** encore non consommée
        bloquerait l'adresse. On la ferme donc explicitement, puis on insère la
        nouvelle — **dans la même transaction** (les deux réussissent ou sont
        annulées ensemble). Si une invitation **réellement en attente** occupe
        déjà la place — y compris l'INSERT concurrent d'une seconde demande —
        l'index lève `UniqueViolation`, traduite en `InvitationConflict` (409).
        """
        try:
            with self.conn, self.conn.cursor(
                cursor_factory=psycopg2.extras.RealDictCursor
            ) as cur:
                # Verrou d'organisation dans la **même transaction** que la
                # clôture/insertion ci-dessous : si l'archivage est validé en
                # premier, `OrgArchived` annule tout — aucune invitation écrite.
                self._lock_org_for_write(cur, org_id)
                cur.execute(
                    """
                    UPDATE invitations
                       SET revoked_at = NOW()
                     WHERE org_id = %s AND email = %s
                       AND consumed_at IS NULL AND revoked_at IS NULL
                       AND expires_at <= NOW()
                    """,
                    (org_id, email),
                )
                cur.execute(
                    """
                    INSERT INTO invitations
                        (org_id, email, full_name, token_hash, permissions, mailbox_ids,
                         expires_at, invited_by, org_role, kind, login, delivery_email,
                         duration_days, duration_months, mailbox_local_part, created_mailbox_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, org_id, email, full_name, permissions, mailbox_ids,
                              expires_at, consumed_at, revoked_at, delivery_status, org_role,
                              kind, login, delivery_email, duration_days, duration_months,
                              mailbox_local_part, created_mailbox_id
                    """,
                    (
                        org_id,
                        email,
                        full_name,
                        token_hash,
                        list(permissions),
                        list(mailbox_ids),
                        expires_at,
                        invited_by,
                        org_role,
                        kind,
                        login,
                        delivery_email,
                        duration_days,
                        duration_months,
                        mailbox_local_part,
                        created_mailbox_id,
                    ),
                )
                row = dict(cur.fetchone())
                cur.execute(
                    """
                    INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                    VALUES (%s, %s, 'invitation_created', NULL, %s::jsonb)
                    """,
                    (org_id, invited_by, json.dumps({"email": email})),
                )
                return row
        except psycopg2.errors.UniqueViolation:
            raise InvitationConflict()

    def list_org_invitations(self, org_id: int) -> list[dict]:
        return self._query(
            """
            SELECT i.id, i.email, i.full_name, i.permissions, i.mailbox_ids,
                   i.expires_at, i.consumed_at, i.revoked_at, i.created_at,
                   i.delivery_status, i.delivery_error, i.org_role, u.email AS invited_by_email,
                   i.kind, i.login, i.delivery_email, i.duration_days, i.duration_months
              FROM invitations i
              LEFT JOIN users u ON u.id = i.invited_by
             WHERE i.org_id = %s
             ORDER BY i.id DESC
            """,
            (org_id,),
        )

    def has_pending_invitation_email(self, org_id: int, email: str) -> bool:
        """Une invitation **réellement en attente** occupe déjà (hôtel, adresse)."""
        row = self._one(
            """
            SELECT 1 FROM invitations
             WHERE org_id = %s AND email = %s
               AND consumed_at IS NULL AND revoked_at IS NULL
               AND expires_at > NOW()
             LIMIT 1
            """,
            (org_id, email),
        )
        return row is not None

    def get_invitation_by_token_hash(self, token_hash: str) -> Optional[dict]:
        return self._one(
            """
            SELECT id, org_id, email, full_name, permissions, mailbox_ids,
                   expires_at, consumed_at, revoked_at, invited_by, org_role,
                   kind, login, delivery_email, duration_days, duration_months
              FROM invitations
             WHERE token_hash = %s
            """,
            (token_hash,),
        )

    def get_invitation(self, invitation_id: int, org_id: int) -> Optional[dict]:
        return self._one(
            """
            SELECT id, org_id, email, full_name, permissions, mailbox_ids,
                   expires_at, consumed_at, revoked_at, delivery_status, delivery_error, org_role,
                   kind, login, delivery_email, duration_days, duration_months
              FROM invitations
             WHERE id = %s AND org_id = %s
            """,
            (invitation_id, org_id),
        )

    def revoke_invitation(self, invitation_id: int, org_id: int, actor_user_id: Optional[int] = None) -> bool:
        with self.conn, self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE invitations SET revoked_at = NOW()
                 WHERE id = %s AND org_id = %s
                   AND consumed_at IS NULL AND revoked_at IS NULL
                """,
                (invitation_id, org_id),
            )
            if cur.rowcount != 1:
                return False
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                SELECT %s, %s, 'invitation_revoked', NULL, jsonb_build_object('invitation_id', id)
                  FROM invitations WHERE id = %s
                """,
                (org_id, actor_user_id, invitation_id),
            )
            return True

    def rotate_invitation_token(self, invitation_id: int, token_hash: str, expires_at: datetime) -> None:
        """Relance : un seul jeton reste valide (l'ancien cesse de fonctionner).

        Le verrou d'organisation est pris **avant** la rotation : un archivage
        validé en premier fait échouer la relance (`OrgArchived`) et l'ancien
        jeton reste inchangé. Aucune échéance n'est modifiée par ailleurs.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                "SELECT org_id FROM invitations WHERE id = %s", (invitation_id,)
            )
            row = cur.fetchone()
            if row is None:
                return
            self._lock_org_for_write(cur, row["org_id"])
            cur.execute(
                """
                UPDATE invitations
                   SET token_hash = %s, expires_at = %s,
                       delivery_status = 'pending', delivery_error = NULL
                 WHERE id = %s
                """,
                (token_hash, expires_at, invitation_id),
            )

    def mark_invitation_delivery(self, invitation_id: int, status: str, error: Optional[str] = None) -> None:
        with self.conn, self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE invitations
                   SET delivery_status = %s, delivery_error = %s, last_sent_at = NOW()
                 WHERE id = %s
                """,
                (status, error, invitation_id),
            )

    def accept_invitation(
        self,
        token_hash: str,
        email: str,
        password_hash: str,
        full_name: str,
        mailbox_ids: list[int],
        access_expires_at: Optional[datetime] = None,
    ) -> Optional[dict]:
        """Consomme le jeton **et** crée le compte avec ses droits, en une transaction.

        Le jeton est consommé par un `UPDATE ... WHERE consumed_at IS NULL` : deux
        validations concurrentes ne peuvent pas produire deux comptes (la seconde
        ne trouve plus de ligne). Toute erreur (e-mail déjà pris, attribution
        invalide) annule la consommation du jeton.

        `access_expires_at` porte l'**échéance d'accès** d'un collaborateur
        externe, calculée **au moment de l'activation** (durée de l'invitation) ;
        `NULL` = accès sans terme (salariés, admins, comptes historiques).

        L'état de l'organisation est vérifié **dans la même transaction** : le
        verrou de ligne (`_lock_org_for_write`) précède la consommation du jeton,
        si bien qu'un archivage validé en premier lève `OrgArchived` et annule
        **tout** — le lien n'est pas consommé et aucun compte n'est créé.
        """
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            # 1) Lire l'invitation candidate (sans verrou) pour connaître son
            #    organisation.
            cur.execute(
                """
                SELECT org_id FROM invitations
                 WHERE token_hash = %s
                   AND consumed_at IS NULL
                   AND revoked_at IS NULL
                   AND expires_at > NOW()
                """,
                (token_hash,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            # 2) Verrou d'organisation (annule tout si archivée).
            self._lock_org_for_write(cur, row["org_id"])
            # 3) Consommer le jeton : la course entre deux activations se résout
            #    ici (la seconde ne trouve plus de ligne).
            cur.execute(
                """
                UPDATE invitations
                   SET consumed_at = NOW()
                 WHERE token_hash = %s
                   AND consumed_at IS NULL
                   AND revoked_at IS NULL
                   AND expires_at > NOW()
                RETURNING id, org_id, email, full_name, permissions, mailbox_ids, org_role
                """,
                (token_hash,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            invitation = dict(row)
            org_role = invitation.get("org_role") or "member"
            # Échéance d'accès : calculée par l'appelant à partir de la durée de
            # l'invitation, **au moment de l'activation** (jamais à la création).
            cur.execute(
                """
                INSERT INTO users
                    (org_id, email, password_hash, full_name, role, org_role,
                     access_migrated_at, access_expires_at)
                VALUES (%s, %s, %s, %s, 'client', %s, NOW(), %s)
                RETURNING id, email, full_name, role, org_role, status, access_expires_at
                """,
                (
                    invitation["org_id"],
                    email,
                    password_hash,
                    full_name or invitation["full_name"] or email,
                    org_role,
                    access_expires_at,
                ),
            )
            created = dict(cur.fetchone())
            # Un administrateur d'hôtel tire tous ses droits de son rôle : on ne
            # lui stocke aucune permission (invariant « droits dérivés du rôle »).
            permissions = (
                []
                if org_role == "admin"
                else [value for value in (invitation["permissions"] or [])]
            )
            cur.execute(
                """
                SELECT id FROM mailboxes
                 WHERE org_id = %s AND id = ANY(%s)
                """,
                (invitation["org_id"], list(mailbox_ids or [])),
            )
            allowed = [row["id"] for row in cur.fetchall()]
            self._write_access(cur, created["id"], permissions, allowed, None)
            cur.execute(
                """
                INSERT INTO access_audit (org_id, actor_user_id, action, target_user_id, details)
                VALUES (%s, NULL, 'invitation_accepted', %s, %s::jsonb)
                """,
                (invitation["org_id"], created["id"], json.dumps({"invitation_id": invitation["id"]})),
            )
            created["org_id"] = invitation["org_id"]
            created["permissions"] = permissions
            created["mailbox_ids"] = allowed
            return created

    # --- Canal d'envoi des invitations (boîte de capture) ------------------
    def insert_outbox_message(self, to_address: str, subject: str, body: str) -> dict:
        with self.conn, self.conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        ) as cur:
            cur.execute(
                """
                INSERT INTO mail_outbox (to_address, subject, body)
                VALUES (%s, %s, %s)
                RETURNING id, to_address, subject, body, created_at
                """,
                (to_address, subject, body),
            )
            return dict(cur.fetchone())

    def list_outbox_messages(self, limit: int = 20) -> list[dict]:
        return self._query(
            """
            SELECT id, to_address, subject, body, created_at, error
              FROM mail_outbox ORDER BY id DESC LIMIT %s
            """,
            (limit,),
        )

    # --- Documents ---------------------------------------------------------
    def list_documents(self, org_id: Optional[int], doc_type: Optional[str]) -> list[dict]:
        rows = self._query(
            """
            SELECT id, doc_type, title, period_start, period_end,
                   amount_cents, status, created_at
            FROM documents
            WHERE (%s::int IS NULL OR org_id = %s)
              AND (%s::text IS NULL OR doc_type = %s)
            ORDER BY created_at DESC
            """,
            (org_id, org_id, doc_type, doc_type),
        )
        return [self._serialize_document(r) for r in rows]

    def get_document(self, doc_id: int) -> Optional[dict]:
        return self._one(
            """
            SELECT id, org_id, doc_type, title, period_start, period_end,
                   file_path, amount_cents, status, created_at
            FROM documents WHERE id = %s
            """,
            (doc_id,),
        )

    @staticmethod
    def _serialize_document(row: dict) -> dict:
        period_start: Optional[date] = row.get("period_start")
        period_end: Optional[date] = row.get("period_end")
        return {
            "id": row["id"],
            "doc_type": row["doc_type"],
            "title": row["title"],
            "period_start": period_start.isoformat() if period_start else None,
            "period_end": period_end.isoformat() if period_end else None,
            "amount_cents": row.get("amount_cents"),
            "status": row["status"],
            "created_at": _iso_utc(row.get("created_at")),
        }
