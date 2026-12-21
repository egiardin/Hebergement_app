"""Section 3 — Documents PDF (comptes rendus & factures)."""
import os

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse

from .. import access
from ..db import PgRepo
from ..deps import get_repo, require_permission

router = APIRouter()

VALID_DOC_TYPES = ("weekly_report", "invoice")


@router.get("")
def list_documents(
    doc_type: str | None = None,
    user: dict = Depends(require_permission(access.DOCUMENTS_READ)),
    repo: PgRepo = Depends(get_repo),
):
    if doc_type is not None and doc_type not in VALID_DOC_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Type de document invalide (attendu : weekly_report ou invoice).",
        )

    # Un admin Pierre en session normale voit tous les documents ; sinon on scope
    # à l'organisation (une session d'assistance reste bornée à son hôtel).
    if access.is_platform_admin(user):
        org_id = None
    else:
        org_id = user.get("org_id")

    return repo.list_documents(org_id, doc_type)


@router.get("/{doc_id}/download")
def download_document(
    doc_id: int,
    inline: bool = False,
    user: dict = Depends(require_permission(access.DOCUMENTS_READ)),
    repo: PgRepo = Depends(get_repo),
):
    doc = repo.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document introuvable.")

    # Seul l'admin Pierre en session normale franchit le périmètre d'hôtel.
    if not access.is_platform_admin(user) and doc.get("org_id") != user.get("org_id"):
        raise HTTPException(status_code=403, detail="Accès refusé.")

    file_path = doc.get("file_path")
    if not file_path or not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Fichier introuvable sur le serveur.")

    return FileResponse(
        file_path,
        media_type="application/pdf",
        filename=os.path.basename(file_path),
        content_disposition_type="inline" if inline else "attachment",
    )
