"""Section 4 — Admin & Impersonation."""
from fastapi import APIRouter, Depends, HTTPException

from ..db import PgRepo
from ..deps import get_repo, require_admin
from ..security import create_access_token, impersonation_expires_minutes

router = APIRouter()


@router.get("/organizations")
def list_organizations(
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    return repo.list_orgs_with_stats(days=7)


@router.post("/impersonate/{org_id}")
def impersonate(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    org = repo.get_org(org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Organisation introuvable.")

    minutes = impersonation_expires_minutes()
    token = create_access_token(
        user,
        org_id=org_id,
        impersonating=True,
        expires_minutes=minutes,
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": minutes * 60,
        "impersonating": True,
        "org": {
            "id": org["id"],
            "name": org["name"],
            "domain": org["domain"],
            "plan": org["plan"],
        },
    }
