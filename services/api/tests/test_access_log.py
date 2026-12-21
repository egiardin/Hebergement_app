"""Masquage des jetons d'invitation dans le journal d'accès.

Le jeton circule dans le **chemin** des deux routes publiques
(`/api/invitations/{token}` et `/api/invitations/{token}/accept`). Le journal
d'accès d'uvicorn consignait l'URL telle quelle : un jeton valide y restait
lisible. Le filtre installé par `app.main` remplace le segment par `***` sans
changer la forme des lignes.
"""
import logging

from uvicorn.logging import AccessFormatter

from app.main import MaskInvitationTokens, mask_invitation_tokens

TOKEN = "Xh8Kq2sV9mTb-4Zf1Lp0Rw7Nc6Yd3Ae5"


def test_token_is_masked_in_the_path():
    assert mask_invitation_tokens(f"/api/invitations/{TOKEN}") == "/api/invitations/***"


def test_token_is_masked_before_the_accept_suffix():
    assert (
        mask_invitation_tokens(f"/api/invitations/{TOKEN}/accept")
        == "/api/invitations/***/accept"
    )


def test_query_string_is_preserved():
    assert (
        mask_invitation_tokens(f"/api/invitations/{TOKEN}?origine=mail")
        == "/api/invitations/***?origine=mail"
    )


def test_other_paths_are_untouched():
    for path in ("/api/invitations", "/api/invitations/", "/api/auth/me", "/dashboard"):
        assert mask_invitation_tokens(path) == path


def _access_record(path: str) -> logging.LogRecord:
    """Ligne d'accès uvicorn : (client, méthode, chemin, version HTTP, statut)."""
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %s',
        args=("1.2.3.4:5678", "GET", path, "1.1", 200),
        exc_info=None,
    )


def test_filter_masks_the_logged_record():
    record = _access_record(f"/api/invitations/{TOKEN}")
    assert MaskInvitationTokens().filter(record) is True
    rendered = AccessFormatter(use_colors=False).format(record)
    assert TOKEN not in rendered
    assert "/api/invitations/***" in rendered
    assert "GET" in rendered and "200" in rendered


def test_filter_leaves_the_other_lines_alone():
    record = _access_record("/api/auth/me")
    MaskInvitationTokens().filter(record)
    assert record.args[2] == "/api/auth/me"


def test_filter_is_installed_on_the_access_logger():
    filters = logging.getLogger("uvicorn.access").filters
    assert any(isinstance(item, MaskInvitationTokens) for item in filters)
