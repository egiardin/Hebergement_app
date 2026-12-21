"""Section 2 — Analytics GEO."""
import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Response, status

from .. import access
from ..db import PgRepo
from ..deps import get_repo, require_admin, require_permission

router = APIRouter()


def resolve_domain(user: dict, domain: str | None) -> str:
    """Le paramètre `domain` est réservé aux admins ; un client est scopé à son domaine.

    Un administrateur **en impersonation** est traité comme un client : il est
    borné au domaine de l'organisation qu'il a ouverte, même si son rôle reste
    « admin » (le rôle est lu en base et n'est pas modifié par l'impersonation).
    """
    if user.get("role") == "admin" and not user.get("impersonating"):
        if not domain:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Le paramètre 'domain' est requis pour un administrateur.",
            )
        return domain

    own_domain = user.get("domain")
    if domain and domain != own_domain:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Accès restreint à votre domaine.",
        )
    if not own_domain:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Aucun domaine associé à votre compte.",
        )
    return own_domain


@router.get("/summary")
def summary(
    days: int = 7,
    domain: str | None = None,
    user: dict = Depends(require_permission(access.ANALYTICS_READ)),
    repo: PgRepo = Depends(get_repo),
):
    target = resolve_domain(user, domain)
    return repo.analytics_summary(target, days)


# L'export CSV est **réservé à l'administration Pierre** (protection existante
# conservée) : un client, même administrateur d'hôtel, ne l'obtient pas.
@router.get("/export.csv")
def export_csv(
    days: int = 30,
    domain: str | None = None,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    if not domain:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Le paramètre 'domain' est requis.",
        )

    rows = repo.analytics_daily_rows(domain, days)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["day", "crawls", "live_fetches", "referrals", "errors_404"])
    for row in rows:
        writer.writerow(
            [
                row.get("day"),
                int(row.get("crawls") or 0),
                int(row.get("live_fetches") or 0),
                int(row.get("referrals") or 0),
                int(row.get("errors_404") or 0),
            ]
        )

    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{domain}-{days}j.csv"'},
    )
