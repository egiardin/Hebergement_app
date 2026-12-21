"""Tests — modèle de rôles et de permissions (`app/access.py`).

Aucune base ni HTTP : on vérifie la **source unique** des décisions d'accès côté
serveur — qui a quel rôle, quels droits, quels modules et quelle page d'arrivée.
Le menu du navigateur n'est qu'une représentation de `modules_for`.
"""
from app import access


def member(*permissions, **overrides):
    user = {
        "id": 7,
        "role": "client",
        "org_id": 1,
        "org_role": "member",
        "permissions": list(permissions),
    }
    user.update(overrides)
    return user


def hotel_admin():
    return {
        "id": 2,
        "role": "client",
        "org_id": 1,
        "org_role": "admin",
        "permissions": list(access.ALL_PERMISSIONS),
        "impersonating": False,
    }


def platform_admin():
    return {
        "id": 1,
        "role": "admin",
        "org_id": None,
        "org_role": "member",
        "permissions": list(access.ALL_PERMISSIONS),
        "impersonating": False,
    }


def impersonation():
    return {
        "id": 1,
        "role": "admin",
        "org_id": 1,
        "org_role": "admin",
        "permissions": list(access.ALL_PERMISSIONS),
        "impersonating": True,
    }


# --- Droits effectifs -------------------------------------------------------

def test_member_keeps_exactly_the_stored_permissions():
    assert access.permissions_for(member("dashboard.read")) == ["dashboard.read"]
    assert access.permissions_for(member("mail.send", "mail.read")) == ["mail.read", "mail.send"]


def test_member_without_stored_permission_has_none():
    assert access.permissions_for(member()) == []


def test_hotel_admin_role_derives_every_permission():
    admin = hotel_admin()
    assert access.is_hotel_admin(admin) is True
    assert access.can_manage_hotel(admin) is True
    assert access.permissions_for(admin) == list(access.ALL_PERMISSIONS)


def test_identity_and_mailbox_count_never_determine_a_role():
    """Le nom, l'adresse et le nombre de boîtes ne font pas d'un compte un admin."""
    suspect = member(
        "mail.read",
        email="direction@hotel-a.localhost",
        full_name="Direction Hôtel A",
        mailbox_ids=[1, 2, 3],
    )
    assert access.is_hotel_admin(suspect) is False
    assert access.can_manage_hotel(suspect) is False
    assert access.HOTEL_MANAGE not in access.permissions_for(suspect)


def test_platform_admin_hierarchy():
    pierre = platform_admin()
    assert access.is_platform_admin(pierre) is True
    assert access.permissions_for(pierre) == list(access.ALL_PERMISSIONS)
    # Un admin d'hôtel ou un membre ne portent jamais l'administration globale.
    assert access.is_platform_admin(hotel_admin()) is False
    assert access.is_platform_admin(member("dashboard.read")) is False


def test_impersonation_is_bounded_to_its_hotel():
    """"Assistance": droits de l'hôtel, mais **jamais** l'administration globale."""
    session = impersonation()
    assert access.is_platform_admin(session) is False
    assert access.is_impersonation(session) is True
    assert access.can_manage_hotel(session) is True
    assert access.permissions_for(session) == list(access.ALL_PERMISSIONS)


# --- Permission plateforme (jamais stockée) --------------------------------

def test_platform_permission_is_only_held_by_the_real_admin():
    assert access.has_permission(platform_admin(), access.PLATFORM_PERMISSION) is True
    assert access.has_permission(hotel_admin(), access.PLATFORM_PERMISSION) is False
    # Même stockée (donnée corrompue), elle n'est jamais honorée pour un client.
    assert access.has_permission(member("admin.global"), access.PLATFORM_PERMISSION) is False


# --- Modules et page d'arrivée (dérivés des droits) -----------------------

def test_modules_and_landing_follow_the_granted_permissions():
    assert [m["key"] for m in access.modules_for(member("dashboard.read"))] == ["dashboard"]
    assert access.landing_path(member("dashboard.read")) == "/dashboard"

    # Sans dashboard.read, la messagerie devient la première page autorisée.
    assert [m["key"] for m in access.modules_for(member("mail.read"))] == ["messagerie"]
    assert access.landing_path(member("mail.read")) == "/messagerie"

    assert [m["key"] for m in access.modules_for(member("hotel.manage"))] == ["hotel"]
    assert access.landing_path(member("hotel.manage")) == "/mon-hotel"


def test_a_member_without_rights_has_no_module_and_no_landing():
    assert access.modules_for(member()) == []
    assert access.landing_path(member()) is None


def test_landing_never_points_to_a_module_without_a_screen():
    # Analytics et Documents ouvrent un droit, mais n'ont **pas encore** d'écran
    # dans l'interface : ils restent listés comme modules (droits conservés) sans
    # jamais servir de page d'arrivée (aucune boucle sur une route inexistante).
    modules = [m["key"] for m in access.modules_for(member("analytics.read", "documents.read"))]
    assert modules == ["analytics", "documents"]
    assert access.landing_path(member("analytics.read")) is None
    assert access.landing_path(member("documents.read")) is None
    # Dès qu'un module livré est accordé, il redevient la page d'arrivée.
    assert access.landing_path(member("documents.read", "mail.read")) == "/messagerie"
    assert access.landing_path(member("analytics.read", "dashboard.read")) == "/dashboard"


def test_module_order_is_stable_and_platform_admin_sees_everything():
    both = member("mail.read", "dashboard.read")
    assert [m["key"] for m in access.modules_for(both)] == ["dashboard", "messagerie"]
    assert access.landing_path(both) == "/dashboard"

    keys = [m["key"] for m in access.modules_for(platform_admin())]
    assert keys == [module["key"] for module in access.MODULES]
    assert access.landing_path(platform_admin()) == "/dashboard"


# --- Délégation -------------------------------------------------------------

def test_delegable_excludes_hotel_administration():
    actor = hotel_admin()
    delegable = access.delegable(actor, access.ALL_PERMISSIONS)
    assert delegable == sorted(access.DELEGABLE_PERMISSIONS)
    assert access.HOTEL_MANAGE not in delegable


def test_delegable_never_exceeds_the_actor_own_rights():
    assert access.delegable(member("dashboard.read"), ["mail.read"]) == []
    assert access.delegable(member("dashboard.read"), ["dashboard.read"]) == ["dashboard.read"]


def test_catalog_lists_only_delegable_permissions():
    keys = [item["key"] for item in access.catalog()]
    assert keys == list(access.DELEGABLE_PERMISSIONS)
    assert access.HOTEL_MANAGE not in keys
